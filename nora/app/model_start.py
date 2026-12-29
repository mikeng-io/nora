"""What a start refuses of her models, told without asking a provider: composing Nora builds each of
these, and the build raises. A changed setting is held to it before it is stored."""

from __future__ import annotations

from collections.abc import Iterator

from nora.agent.bedrock import BedrockConnection
from nora.agent.bedrock_models import facts_for
from nora.agent.factory import ModelSpec
from nora.agent.tool_choice import AFTER_SPEAKING
from nora.app.composition_lesson_check import independent_judge_model
from nora.config import Config
from nora.config.models import BEDROCK, provider_for


def _specs(cfg: Config) -> Iterator[tuple[str, ModelSpec]]:
    """Each model a start builds for a purpose, with the settings it is built with."""
    llm, summons = cfg.llm, cfg.social.instagram

    def spec(model: str, max_tokens: int, effort: str, *, temperature: float = llm.temperature,
             ) -> ModelSpec:
        return ModelSpec(model, max_tokens, temperature, effort, AFTER_SPEAKING)

    judge, long = independent_judge_model(cfg), cfg.dreamer_max_tokens()
    judging = cfg.lessons.check_reasoning_effort or "low"
    reflecting = cfg.endpoint("dreamer", cfg.dreamer_model())[2]
    yield "tag", ModelSpec(
        cfg.endpoint("tag", llm.model)[2], llm.max_tokens, llm.temperature, llm.reasoning_effort)
    yield "proactive", spec(cfg.endpoint("proactive", llm.model)[2],
                            cfg.proactive.max_tokens or llm.max_tokens,
                            cfg.proactive.reasoning_effort)
    if summons.enabled and summons.summons.enabled:
        yield "summons", spec(
            cfg.endpoint("summons", llm.model)[2], llm.max_tokens, llm.reasoning_effort)
    yield "dreamer", spec(reflecting, long, cfg.dreamer.reasoning_effort or llm.reasoning_effort)
    if cfg.cognition.reviser.enabled:
        yield "dreamer", spec(reflecting, cfg.cognition.reviser.max_tokens, "low")
    yield "lesson_check", spec(judge, cfg.lessons.check_max_tokens, judging, temperature=0.0)
    yield "lesson_check", spec(judge, long, judging, temperature=0.0)
    if cfg.subagent.enabled:
        yield "subagent", spec(cfg.endpoint("subagent", cfg.dreamer_model())[2], long,
                               cfg.subagent.reasoning_effort)


def check_sign_in(cfg: Config) -> None:
    """Raise what a start would where a model runs on Bedrock and this process has no AWS sign-in:
    `ModelChoiceError`. The connection is made as a start makes it, and asks no model."""
    used = (provider_for(cfg, purpose) for purpose, _ in _specs(cfg))
    for region in sorted({one.region for one in used if one is not None and one.api == BEDROCK}):
        BedrockConnection(region=region, timeout_seconds=cfg.llm.timeout_seconds)


def check_models(cfg: Config) -> None:
    """Raise what a start would: `StartupError` where one model would judge its own lessons,
    `ModelChoiceError` where a Bedrock model does not run as it is set."""
    for purpose, spec in _specs(cfg):
        provider = provider_for(cfg, purpose)
        if provider is not None and provider.api == BEDROCK:
            facts_for(spec.model, provider.region).check(
                max_tokens=spec.max_tokens, temperature=spec.temperature,
                effort=spec.reasoning_effort, tool_choice=spec.tool_choice)
