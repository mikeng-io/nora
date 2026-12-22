"""One provider setting puts Nora's agents on Bedrock, and a half-filled one stops the start."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest
from pydantic import ValidationError

from nora.agent.bedrock import BedrockConnection
from nora.agent.bedrock_models import MODELS, ModelChoiceError
from nora.app.composition_dreamer import dreamer_model_source
from nora.app.composition_lesson_check import build_graph_lesson_check
from nora.app.composition_models import lane, source
from nora.app.raw_clients import _SourceCompletionClient
from nora.config import Config, load
from nora.doctrine.loader import DoctrineStore
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.metrics import Metrics
from nora.subject.model_gateway import ModelGateway
from tests.builders import override_config
from tests.unit.bedrock_wire import ERGO, NOVA, REGION

AWS = {"api": "bedrock-converse", "region": REGION}


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "generated")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "generated")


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
    cfg = _config(example_config_path, model=ERGO)
    wiring = lane(cfg)
    with pytest.raises(ModelChoiceError, match=r"amazon\.ergo-1\.0"):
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


def test_loading_asks_for_no_model_key(example_config_path, monkeypatch):
    text = example_config_path.read_text()
    for old, new in (
        ('base_url = "http://localhost:20128/v1"\napi_key_env = "OMNIROUTE_API_KEY"',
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


@pytest.mark.parametrize("facts", MODELS, ids=lambda facts: facts.model)
def test_every_model_fact_names_its_aws_page(facts):
    assert set(facts.sources) == {field.name for field in fields(facts)} - {"sources"}
    assert all(url.startswith("https://docs.aws.amazon.com/") for url in facts.sources.values())
