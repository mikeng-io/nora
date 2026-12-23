from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from nora.agent import factory, tool_choice
from nora.app.agent_runner import LiveAgentRunner
from nora.app.composition_helpers import _reasoning_effort
from nora.app.composition_skills import skill_catalogue_source
from nora.domain.learned_skills import LearnedSkillSource
from nora.domain.model_spending import ModelPrice, ModelSpending
from nora.infra.sql.model_spending import SqlModelSpending
from nora.skills.catalogue import SkillCatalogueSource

"""Model-lane wiring steps: clients, runners and limits."""


@dataclass(frozen=True)
class LaneWiring:
    client: Any
    extra_model_clients: Any
    model_client_for: Any
    route_model: Any
    tier: Any


def model_spending(cfg: Any, engine: Any, metrics: Any) -> ModelSpending | None:
    """The month's spending limit every model client asks, or None when none is set."""
    settings = cfg.model_spending
    if settings.monthly_limit_usd is None:
        return None
    return ModelSpending(
        SqlModelSpending(engine), limit=settings.monthly_limit_usd,
        background_share=settings.background_share, metrics=metrics,
        prices={model: ModelPrice(price.input, price.cached_input, price.output)
                for model, price in settings.prices.items()},
    )


def lane(cfg: Any, spending: ModelSpending | None = None)-> LaneWiring:


    tier = cfg.llm
    url, api_key, _ = cfg.endpoint("tag")
    client = factory.connect(
        address=url, api_key=api_key, timeout_seconds=tier.timeout_seconds, spending=spending)
    routed_clients: dict[str, factory.ModelConnection] = {}
    extra_model_clients: list[factory.ModelConnection] = []

    def model_client_for(purpose: str)-> factory.ModelConnection:

        url, key, _ = cfg.endpoint(purpose)
        if (url, key) == cfg.endpoint("tag")[:2]:
            return client
        route = cfg.model_routes.get(purpose)
        name = route.provider if route and route.provider else cfg.llm.provider
        if name not in routed_clients:
            routed_clients[name] = factory.connect(
                address=url, api_key=key, timeout_seconds=tier.timeout_seconds,
                spending=spending)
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
    )
    return RunnerWiring(runner=runner, skills=skills)


@dataclass(frozen=True)
class RunnersWiring:
    limits: Any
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
    summons_runner: LiveAgentRunner | None = None
    if summons_wired:
        summons_runner = LiveAgentRunner(
            models=factory.ModelSource(
                client=model_client_for("summons"),
                spec=factory.ModelSpec(
                    model=route_model("summons", tier.model),
                    max_tokens=tier.max_tokens,
                    temperature=tier.temperature,
                    reasoning_effort=tier.reasoning_effort,
                    tool_choice=tool_choice.AFTER_SPEAKING,
                ),
            ),
            retry=factory.build_retry_policy(timeout_seconds=tier.timeout_seconds),
            skills=None,
            agent_name=cfg.agent.name,
            metrics=metrics,
        )
    # `output_tokens` comes from `[llm.limits]`, NOT from `tier.max_tokens`: the two are
    # separate values, and tying them would make the whole loop's output budget equal to one
    # call's ceiling — see `factory.build_limits`.
    limits = factory.build_limits(
        output_tokens=tier.limits.output_tokens,
        turns=tier.limits.turns,
        total_tokens=tier.limits.total_tokens,
    )
    return RunnersWiring(
        limits=limits,
        proactive_runner=proactive_runner,
        summons_runner=summons_runner,
    )
