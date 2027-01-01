"""A route override cannot make the wake review its own lessons."""

from pathlib import Path

import pytest

from nora.app.composition_lesson_check import build_graph_lesson_check, independent_judge_model
from nora.app.startup import StartupError
from nora.config import ConfigError, ModelRoute, load
from nora.doctrine.loader import DoctrineStore
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.metrics import Metrics


@pytest.mark.parametrize("enabled", [False, True])
def test_graph_wake_refuses_the_same_resolved_model_with_legacy_lessons_on_or_off(
    example_config, enabled,
):
    cfg = example_config.model_copy(update={
        "lessons": example_config.lessons.model_copy(update={"enabled": enabled}),
        "judge": example_config.judge.model_copy(update={"model": "configured-check"}),
        "model_routes": {
            "lesson_check": ModelRoute(model="resolved-model"),
            "dreamer": ModelRoute(model="resolved-model"),
        },
    })

    metrics = Metrics()
    source = Path(__file__).resolve().parents[2] / "nora"
    doctrine = DoctrineStore(source / "doctrine", metrics=metrics)
    instructions = DreamerInstructions(source / "prompts" / "reflection", metrics=metrics)

    def client(purpose):
        assert purpose == "lesson_check"
        return object()

    with pytest.raises(StartupError, match="Graph lesson check requires an independent model"):
        build_graph_lesson_check(cfg, doctrine, instructions, client, metrics)

    distinct = cfg.model_copy(update={"model_routes": {
        **cfg.model_routes, "dreamer": ModelRoute(model="other-model"),
    }})
    checker = build_graph_lesson_check(distinct, doctrine, instructions, client, metrics)
    assert checker is not None and checker.model == "resolved-model"

    configured = distinct.model_copy(update={
        "model_routes": {"dreamer": ModelRoute(model="other-model")},
    })
    checker = build_graph_lesson_check(configured, doctrine, instructions, client, metrics)
    assert checker is not None and checker.model == "configured-check"


@pytest.mark.parametrize(("check", "dreams", "one"), [
    ("openai/gpt-x", "gpt-x", True), ("gpt-x", "openai/gpt-x", True), ("a/gpt-x", "b/gpt-x", True),
    ("openai/gpt-x", "openai/gpt-y", False), ("gpt-x", "gpt-x-mini", False),
])
def test_one_model_under_two_providers_does_not_check_itself(example_config, check, dreams, one):
    cfg = example_config.model_copy(update={"model_routes": {
        "lesson_check": ModelRoute(model=check), "dreamer": ModelRoute(model=dreams)}})
    if one:
        with pytest.raises(StartupError, match="requires an independent model"):
            independent_judge_model(cfg)
    else:
        assert independent_judge_model(cfg) == check


def test_config_loads_judge_model_and_refuses_the_retired_key(example_config_path, tmp_path):
    current = example_config_path.read_text().replace(
        '[judge]\nmodel = "your-judge-model-id"', '[judge]\nmodel = "fixture-independent-judge"',
    )
    path = tmp_path / "config.toml"
    path.write_text(current)
    assert load(path, require_secrets=False).judge.model == "fixture-independent-judge"

    path.write_text(current.replace("[lessons]\n", '[lessons]\ncheck_model = "fixture-old"\n'))
    with pytest.raises(ConfigError, match=r"\[lessons\] check_model has moved to \[judge\] model"):
        load(path, require_secrets=False)
