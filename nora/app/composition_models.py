from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from nora.agent import factory, tool_choice
from nora.app.agent_runner import LiveAgentRunner
from nora.app.composition_helpers import _reasoning_effort
from nora.app.composition_skills import skill_catalogue_source
from nora.domain.learned_skills import LearnedSkillSource
from nora.domain.model_answers import ModelAnswers
from nora.skills.catalogue import SkillCatalogueSource

"""Model-lane wiring steps: clients, runners and limits."""


@dataclass(frozen=True)
class LaneWiring:
    client: Any
    extra_model_clients: Any
    model_client_for: Any
    route_model: Any
    tier: Any


def lane(cfg: Any)-> LaneWiring:


    tier = cfg.llm
    default_provider = cfg.providers.get(cfg.llm.provider) if cfg.llm.provider else None
    url, api_key, _ = cfg.endpoint("tag")
    client = factory.connect(
        address=url, api_key=api_key, timeout_seconds=tier.timeout_seconds,
        headers=default_provider.headers if default_provider else None,
        session_header=default_provider.session_header if default_provider else "",
    )
    routed_clients: dict[str, factory.ModelConnection] = {}
    extra_model_clients: list[factory.ModelConnection] = []

    def model_client_for(purpose: str)-> factory.ModelConnection:

        url, key, _ = cfg.endpoint(purpose)
        route = cfg.model_routes.get(purpose)
        name = route.provider if route and route.provider else cfg.llm.provider
        if (url, key) == cfg.endpoint("tag")[:2] and name == cfg.llm.provider:
            return client
        if name not in routed_clients:
            provider = cfg.providers.get(name) if name else None
            routed_clients[name] = factory.connect(
                address=url, api_key=key, timeout_seconds=tier.timeout_seconds,
                headers=provider.headers if provider else None,
                session_header=provider.session_header if provider else "",
            )
            extra_model_clients.append(routed_clients[name])
        return routed_clients[name]

    def route_model(purpose: str, model: str = "") -> str:

        return cast(str, cfg.endpoint(purpose, model)[2])

    return LaneWiring(
        client=client,
        extra_model_clients=extra_model_clients,
        model_client_for=model_client_for,
        route_model=route_model,
        tier=tier,
    )


@dataclass(frozen=True)
class SourceWiring:
    models: Any


def source(client: Any, route_model: Any, tier: Any)-> SourceWiring:

    # Share the client but isolate each tag's mutable tool choice.
    models = factory.ModelSource(
        client=client,
        spec=factory.ModelSpec(
            model=route_model("tag", tier.model),
            max_tokens=tier.max_tokens,
            temperature=tier.temperature,
            reasoning_effort=tier.reasoning_effort,
        ),
    )
    return SourceWiring(models=models)


@dataclass(frozen=True)
class RunnerWiring:
    runner: Any
    # One catalogue source for every tag-path runner, so the learned source is wired once.
    skills: SkillCatalogueSource


def build_runner(
    cfg: Any, metrics: Any, models: Any, tier: Any, *, learned: LearnedSkillSource | None = None,
    answers: ModelAnswers | None = None,
) -> RunnerWiring:

    skills = skill_catalogue_source(cfg, learned=learned)
    runner = LiveAgentRunner(
        models=models,
        # Derived from the same `timeout_seconds` the invoke stage enforces, so
        # a throttle can never be misreported as a timeout (see
        # `factory.build_retry_policy`).
        retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
        skills=skills,
        agent_name=cfg.agent.name,
        # The process-wide registry, not a private one — `nora_tagtrace_
        # truncations_total` has to land where `/metrics` reads it.
        metrics=metrics,
        answers=answers,
    )
    return RunnerWiring(runner=runner, skills=skills)


@dataclass(frozen=True)
class RunnersWiring:
    limits: Any
    look_runner: Any
    proactive_runner: Any
    summons_runner: Any


def runners(
    cfg: Any, metrics: Any, model_client_for: Any, route_model: Any,
    summons_wired: Any, tier: Any, skills: SkillCatalogueSource,
) -> RunnersWiring:


    def _auto_runner(
        effort: str, source: str, max_tokens: int | None = None,
    ) -> LiveAgentRunner:
        return LiveAgentRunner(
            models=factory.ModelSource(
                client=model_client_for(source.split("]")[0].lstrip("[")),
                spec=factory.ModelSpec(
                    model=route_model(source.split("]")[0].lstrip("["), tier.model),
                    max_tokens=max_tokens or tier.max_tokens,
                    temperature=tier.temperature,
                    reasoning_effort=str(_reasoning_effort(effort, source=source)),
                    tool_choice=tool_choice.AFTER_SPEAKING,
                ),
            ),
            retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
            skills=skills,
            agent_name=cfg.agent.name,
            metrics=metrics,
        )

    proactive_runner = _auto_runner(
        cfg.proactive.reasoning_effort,
        "[proactive] reasoning_effort",
        max_tokens=cfg.proactive.max_tokens,
    )
    # Allow silence on public summons because required tool choice would force a call.
    def _may_be_silent(purpose: str, skills: SkillCatalogueSource | None) -> LiveAgentRunner:
        return LiveAgentRunner(
            models=factory.ModelSource(
                client=model_client_for(purpose),
                spec=factory.ModelSpec(
                    model=route_model(purpose, tier.model),
                    max_tokens=tier.max_tokens,
                    temperature=tier.temperature,
                    reasoning_effort=tier.reasoning_effort,
                    tool_choice=tool_choice.AFTER_SPEAKING,
                ),
            ),
            retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
            skills=skills,
            agent_name=cfg.agent.name,
            metrics=metrics,
        )

    summons_runner = _may_be_silent("summons", None) if summons_wired else None
    # A look at a room that went quiet is the answering turn's own model and effort.
    look_runner = _may_be_silent("tag", skills)
    # `output_tokens` comes from `[llm.limits]`, NOT from `tier.max_tokens`: the two are
    # separate values, and tying them would make the whole loop's output budget equal to one
    # call's ceiling — see `factory.build_limits`.
    limits = factory.build_limits(
        output_tokens=tier.limits.output_tokens,
        turns=tier.limits.turns,
        total_tokens=tier.limits.total_tokens,
    )
    return RunnersWiring(
        limits=limits, look_runner=look_runner,
        proactive_runner=proactive_runner,
        summons_runner=summons_runner,
    )
