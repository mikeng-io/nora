"""One provider setting puts Nora's agents on Bedrock, and a half-filled one stops the start."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from nora.__main__ import StartupError, build_app
from nora.agent.bedrock import BedrockConnection
from nora.agent.bedrock_models import ModelChoiceError
from nora.app.composition_dreamer import dreamer_model_source
from nora.app.composition_lesson_check import build_graph_lesson_check
from nora.app.composition_models import lane, source
from nora.app.model_start import check_models
from nora.app.raw_clients import _SourceCompletionClient
from nora.config import Config, ProviderConfig, load
from nora.doctrine.loader import DoctrineStore
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.metrics import Metrics
from nora.subject.model_gateway import ModelGateway
from tests.builders import override_config
from tests.unit.bedrock_wire import ERGO, NOVA, REGION, made_up_sign_in

AWS = {"api": "bedrock-converse", "region": REGION}


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch, tmp_path):
    made_up_sign_in(monkeypatch, tmp_path)


def _config(path, provider=AWS, comprehension=False, **llm) -> Config:
    data = load(path, require_secrets=False).model_dump(mode="python", exclude_unset=True)
    data["providers"] = {"aws": provider}
    data["llm"] |= {"provider": "aws", "model": NOVA, "reasoning_effort": "none", **llm}
    data["dreamer"] |= {"model": ERGO, "reasoning_effort": "low", "max_tokens": 16_000}
    data["media"]["comprehension"] = comprehension
    return Config.model_validate(data, context={"base": path.parent})


def test_the_lesson_check_reads_from_the_bedrock_connection_too(example_config_path):
    cfg = _config(example_config_path)
    cfg = override_config(cfg, {"judge.model": NOVA, "lessons.check_reasoning_effort": "low"})
    metrics, nora = Metrics(), Path(__file__).resolve().parents[2] / "nora"
    check = build_graph_lesson_check(
        cfg, DoctrineStore(nora / "doctrine", metrics=metrics),
        DreamerInstructions(nora / "prompts" / "reflection", metrics=metrics),
        lane(cfg).model_client_for, metrics)
    assert check is not None and check.model == NOVA
    assert isinstance(check._client, _SourceCompletionClient)


async def test_one_provider_puts_conversation_and_reflection_on_one_connection(
        example_config_path):
    cfg = _config(example_config_path)
    wiring = lane(cfg)
    assert isinstance(wiring.client, BedrockConnection) and wiring.client.region == REGION
    assert wiring.model_client_for("dreamer") is wiring.client
    models = source(wiring.client, wiring.route_model, wiring.tier).models
    dream = dreamer_model_source(cfg, cfg.llm, ERGO, wiring.client)
    assert models.create().get_config()["model_id"] == NOVA
    assert dream.create().get_config()["model_id"] == ERGO


def test_an_unusable_model_stops_the_start(example_config_path):
    cfg = _config(example_config_path, model="global.amazon.made-up-1.0")
    wiring = lane(cfg)
    with pytest.raises(ModelChoiceError, match=r"amazon\.made-up-1\.0"):
        source(wiring.client, wiring.route_model, wiring.tier)


@pytest.mark.parametrize(("provider", "named"), [
    ({"api": "bedrock-converse"}, "requires region"),
    ({**AWS, "region": "singapore"}, "not an AWS Region name"),
    ({**AWS, "api_key_env": "SOME_KEY"}, "takes no api_key_env"),
    ({**AWS, "base_url": "https://a.invalid"}, "takes no base_url"),
    ({"base_url": "https://a.invalid"}, "requires api_key_env"),
    ({"base_url": "https://a.invalid", "api_key_env": "K", "region": REGION}, "takes no region"),
])
def test_a_half_filled_provider_names_what_is_wrong(example_config_path, provider, named):
    with pytest.raises(ValidationError, match=named):
        _config(example_config_path, provider)


def test_a_feature_without_a_bedrock_path_is_refused_by_name(example_config_path):
    with pytest.raises(ValidationError, match=r"vision cannot run .*comprehension = false"):
        _config(example_config_path, comprehension=True)


@pytest.mark.parametrize(("llm", "said"), [
    ({"model": "generated.model-v1:0"}, "not a Bedrock model"),
    ({"model": NOVA, "reasoning_effort": "high"}, "does not run at"),
    ({"model": NOVA, "reasoning_effort": "low"}, "required tool"),
])
def test_a_model_or_an_effort_that_cannot_run_is_told_without_a_call(
        example_config_path, llm, said):
    fits = override_config(_config(example_config_path), {
        "judge.model": NOVA, "proactive.reasoning_effort": "low"})
    check_models(fits)
    with pytest.raises(ModelChoiceError, match=said):
        check_models(override_config(fits, {f"llm.{key}": value for key, value in llm.items()}))


def test_loading_asks_for_no_model_key(example_config_path, monkeypatch):
    text = example_config_path.read_text()
    for old, new in (
        ('base_url = "https://api.openai.com/v1"\napi_key_env = "OMNIROUTE_API_KEY"',
         'provider = "aws"'),
        ("comprehension = true", "comprehension = false"),
    ):
        assert old in text
        text = text.replace(old, new, 1)
    example_config_path.write_text(
        text + f'\n[providers.aws]\napi = "bedrock-converse"\nregion = "{REGION}"\n')
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    assert load(example_config_path).endpoint("tag")[:2] == (f"bedrock-converse://{REGION}", "")


def test_a_live_eval_plan_refuses_a_bedrock_subject(example_config_path):
    address, _, model = _config(example_config_path).endpoint("tag")
    with pytest.raises(ValueError, match="plain http"):
        ModelGateway(upstream=address, models=frozenset({model}))


async def test_a_refused_model_is_printed_as_a_failed_start(
        example_config_path, monkeypatch, registered_trace_providers):
    async def refuse(*_, **__):
        raise ModelChoiceError("amazon.ergo-1.0: generated refusal")

    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated")
    monkeypatch.setattr("nora.__main__.build_dependencies", refuse)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    root.handlers = []
    try:
        with pytest.raises(StartupError, match="generated refusal"):
            await build_app(example_config_path)
    finally:
        root.handlers, root.level = handlers, level


def test_the_configured_timeout_reaches_the_client(example_config_path):
    cfg = _config(example_config_path, timeout_seconds=123)
    assert lane(cfg).client.client.meta.config.read_timeout == 123


@pytest.mark.parametrize("empty", ["base_url", "api_key_env"])
def test_an_unused_provider_with_an_empty_field_still_loads(example_config_path, empty):
    block = {"base_url": "https://a.invalid", "api_key_env": "K", empty: ""}
    assert ProviderConfig.model_validate(block).address == block["base_url"]


def test_a_media_provider_cannot_be_bedrock(example_config_path):
    data = load(example_config_path, require_secrets=False).model_dump(
        mode="python", exclude_unset=True)
    data["providers"] = {"aws": AWS}
    data["media"]["describe"]["image"] |= {"provider": "aws", "model": NOVA}
    with pytest.raises(ValidationError, match="a media provider must be openai-chat-completions"):
        Config.model_validate(data, context={"base": example_config_path.parent})


async def test_reading_a_picture_says_bedrock_cannot(example_config_path):
    client = lane(_config(example_config_path)).model_client_for("vision")
    with pytest.raises(RuntimeError, match=r"reading pictures.*\[model_routes\.vision\]"):
        _ = client.chat
