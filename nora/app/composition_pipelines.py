"""Ingest and engagement pipeline wiring steps."""

from __future__ import annotations

from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import nora.location as location_area
from nora.agent.egress import LeakGuard
from nora.agent.shared_state import shared_reader
from nora.app.assembler import build_assembler, lineage_policy
from nora.app.composition_asked_about import turn_reads
from nora.app.composition_lesson_check import build_graph_lesson_check
from nora.app.composition_recognition import face_references
from nora.app.composition_skills import learned_skill_rules
from nora.app.dispatch import Dispatcher
from nora.app.wake_rooms import WakeRoomSlots
from nora.domain.time_text import HER_ZONE
from nora.engagement.pipeline import EngagementPipeline
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.ingest.pipeline import IngestPipeline
from nora.skills.catalogue import SkillCatalogueSource


@dataclass(frozen=True)
class SharedWiring:
    _spawn: Any
    assembler: Any
    action_state: Any


def build_shared(
    access: Any, allowlist: Any, record_store: Any, background: Any, cfg: Any,
    clock: Any, as_of: Any, computer_context: Any, documents_context: Any,
    engine: Any, media_join: Any,
    metrics: Any,
    observation_store: Any, persons: Any, presence_reader: Any,
    quote_window: Any, registry: Any,
    rosters: Any, subagents_context: Any, tag_trace_store: Any,
    unit_rooms: Any, managed: Any, documents_store: Any, screen: Any,
) -> SharedWiring:
    history = SqlTranscriptHistory(engine)
    action_state = shared_reader(
        transcript_history=history, traces=tag_trace_store,
        ai_peer=cfg.agent.name, rooms_of_unit=lambda unit: unit_rooms.get(unit, ()),
    )
    assembler = build_assembler(
        cfg,
        access=access,
        record_store=record_store,
        persons=persons,
        metrics=metrics,
        clock=clock,
        as_of=as_of,
        rosters=rosters,
        self_ids=registry.self_aliases(),
        policy=allowlist,
        # Share the media join so transcripts, notes and deliberate reads agree about stored
        # descriptions.
        media_join=media_join,
        # Use the same quote-window resolver as fire turns.
        quote_window=quote_window,
        presence=presence_reader,
        # `<computer>`: `None` while
        # `[computer]` is off; the same reader the fire path gets.
        computer=computer_context,
        documents=documents_context,
        # `<subagents>`: `None` while `[subagent]` is off. The worker is
        # attached below, beside the desk's. Not given to the fire path.
        subagents=subagents_context,
        # The typed source events of the transcript window and the room's
        # folded object heads for the standing slot: the ONE store the bridge
        # writes (docs/design/platform/observations.md).
        observations=observation_store,
        portal_lines=history,
        asked_about=turn_reads(
            cfg=cfg, metrics=metrics, engine=engine, access=access, managed=managed,
            policy=allowlist,
            documents=documents_store, screen=screen,
            lineage=lineage_policy(cfg, policy=allowlist, persons=persons, access=access)),
    )

    def _spawn(coro: Coroutine[Any, Any, None]) -> None:

        # Discard the task handle to satisfy the ingest pipeline's fire-and-forget contract.
        background.spawn(coro)

    return SharedWiring(
        _spawn=_spawn, assembler=assembler, action_state=action_state,
    )


@dataclass(frozen=True)
class IngestWiring:
    ingest: Any


def build_ingest(
    _spawn: Any, access: Any, allowlist: Any, record_store: Any, blobs: Any,
    cfg: Any, comprehension: Any, media_objects: Any, media_sources: Any,
    metrics: Any, policy: Any,
    sticker_reader: Any, transcriber: Any, link_step: Any = None,
) -> IngestWiring:
    ingest = IngestPipeline(
        record_store=record_store,
        policy=policy,
        allowlist=allowlist,
        access=access,
        metrics=metrics,
        spawn=_spawn,
        media_sources=media_sources,
        blobs=blobs,
        media_store=media_objects,
        stickers=sticker_reader,
        transcriber=transcriber,
        comprehension=comprehension,
        language=cfg.speech.stt.language, link_step=link_step,
    )
    return IngestWiring(ingest=ingest)


def build_graph_admission(
    memory_wire: Any, objective: Any, cfg: Any, engine: Any,
    access: Any,
    persons: Any, policy: Any, doctrine_store: Any, content_checks: bool,
    metrics: Any, slots: Any, model_client_for: Any, *, skills: SkillCatalogueSource,
    who_is_there: Any,
) -> Any:
    return memory_wire.admission(
        engine, persons, policy,
        LeakGuard(doctrine_store.get(applies_to="tag"), cfg.doctrine.canary),
        content_checks=content_checks, access=access, room_slots=WakeRoomSlots(policy, slots),
        # The days of a claim's support and of an event follow the setting already; what is read
        # and written here follows the graph's reads, until step 4 of nora-work issue 206.
        zone=HER_ZONE, counted_by=ZoneInfo(cfg.cognition.timezone),
        lesson_checker=build_graph_lesson_check(
            cfg, doctrine_store, objective, model_client_for, metrics,
        ),
        skill_rules=learned_skill_rules(cfg, skills),
        metrics=metrics, consent=face_references(cfg, engine, access),
        event_places=(location_area.wire.saved_place_names(engine, tz_name=HER_ZONE.key)
                      if cfg.cognition.intention_events else None),
        who_is_there=who_is_there,
    )


@dataclass(frozen=True)
class EngagementWiring:
    engagement: Any


def build_engagement(
    access: Any, allowlist: Any, assembler: Any, record_store: Any, background: Any,
    cfg: Any, clock: Any, debounce: Any,
    decision_log: Any, doctrine_store: Any, limits: Any, llm_state: Any,
    metrics: Any, persons: Any, preview_source: Any,
    reasoning_strip_store: Any, registry: Any, room_commands: Any,
    rosters: Any, runner: Any,
    slots: Any, tag_trace_store: Any, tier: Any, tool_call_log_store: Any,
    tool_registry: Any, graph: Any, engine: Any, sending: Any, look_runner: Any,
) -> EngagementWiring:

    engagement = EngagementPipeline(
        access=access,
        # EVERY built adapter, not just Signal's: a tag is answered on the
        # platform it arrived from, and `registry.adapters` is exactly the set
        # of platforms this process can both hear and speak on.
        adapters=dict(registry.adapters),
        record_store=record_store,
        persons=persons,
        doctrine_store=doctrine_store,
        context_assembler=assembler, graph=graph,
        runner=runner,
        tool_registry=tool_registry,
        # Read MCP permissions from the policy that already admitted this conversation.
        policy=allowlist,
        debounce=debounce,
        canary=cfg.doctrine.canary,
        display_name=cfg.doctrine.display_name,
        ai_peer=cfg.agent.name,
        context_window=cfg.store.context_window,
        timeout_seconds=tier.timeout_seconds,
        limits=limits,
        defer_tools=cfg.llm.defer_tools,
        metrics=metrics,
        spawn=background.spawn,
        llm_state=llm_state,
        reactions=cfg.engagement.reactions.enabled,
        rosters=rosters,
        preview_source=preview_source,
        slots=slots,
        clock=clock,
        tool_call_log_store=tool_call_log_store,
        reasoning_strip_store=reasoning_strip_store,
        tag_trace_store=tag_trace_store,
        # The shared decision log. The tag path only WRITES: somebody addressed her, so it is
        # never in doubt about whether to speak. What it writes is what the other two deciders
        # could not see.
        decisions=decision_log,
        # The `!!!member` invocation — the SAME object the tool registry's
        # `member_update` calls, so command and semantic tool share one
        # authenticated path.
        room_commands=room_commands,
        portal_lines=SqlTranscriptHistory(engine),
        sending=sending, look_runner=look_runner,
    )
    return EngagementWiring(engagement=engagement)


@dataclass(frozen=True)
class DispatcherWiring:
    dispatcher: Any


def build_dispatcher(
    background: Any, engagement: Any, ingest: Any,
    room_command: Any = None,
) -> DispatcherWiring:

    dispatcher = Dispatcher(
        ingest=ingest,
        engagement=engagement,
        background=background,
        room_command=room_command,
    )
    return DispatcherWiring(dispatcher=dispatcher)
