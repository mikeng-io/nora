"""Drive the existing public occasion's turn with a generated, already resolved context."""
from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from nora.agent import factory, tool_choice
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import RuntimeDeps, ToolCollaborators
from nora.app.agent_runner import LiveAgentRunner
from nora.app.summons import SummonsOccasion
from nora.domain.summons import SummonsContext
from nora.subject.obtain import Subject
from nora.testing import InMemorySummonsLedger


async def turn(subject: Subject, context: SummonsContext) -> tuple[tuple[str, ...], str | None]:
    """The public grant and no-room guard are owned by SummonsOccasion._turn.

    Bridge discovery/publication are outside this generated resolved-input case.
    No room reader or private registry is passed into the occasion.
    """
    from datetime import timedelta

    room_runner = subject.deps.engagement._runner
    models = room_runner._models
    url, key, model = subject.cfg.endpoint('summons', models._spec.model)
    owns_client = (url, key) != subject.cfg.endpoint('tag')[:2]
    client = factory.connect(
        address=url, api_key=key, timeout_seconds=subject.cfg.llm.timeout_seconds,
    ) if owns_client else models._client
    runner = LiveAgentRunner(
        models=factory.ModelSource(client=client,
            spec=replace(models._spec, model=model, tool_choice=tool_choice.AFTER_SPEAKING)),
        retry=room_runner._retry, skills=None,
        agent_name=subject.cfg.agent.name, metrics=subject.deps.metrics,
    )
    occasion = SummonsOccasion(
        client=None, ledger=InMemorySummonsLedger(), summoners=None,
        persons=subject.deps.persons, doctrine_store=subject.deps.doctrine_store,
        registry=ToolRegistry(
            zone=subject.cfg.cognition.zone,
            collaborators=ToolCollaborators(
                runtime=RuntimeDeps(
                    display_name=subject.cfg.doctrine.display_name,
                    content_checks=subject.cfg.content_checks.enabled,
                ),
            ),
        ),
        runner=runner, metrics=subject.deps.metrics, canary=subject.cfg.doctrine.canary,
        handle='noraexample', mode='dry_run', max_age=timedelta(hours=1),
        limits=subject.deps.engagement._limits,
        timeout_seconds=subject.cfg.llm.timeout_seconds, clock=lambda: context.now,
        zone=subject.cfg.cognition.zone,
        content_checks=subject.cfg.content_checks.enabled,
    )
    try:
        return await occasion._turn(uuid4(), context=context, now=context.now)
    finally:
        if owns_client:
            await client.close()
