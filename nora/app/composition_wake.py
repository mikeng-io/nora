"""Compose the graph wake on the Dreamer runtime and the shared admission."""

import functools
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.access import IdentityAccess
from nora.agent.dreamer import (
    TOOL_RESULT_CAPS,
    AdaptorBudget,
    DreamerRuntime,
    DreamToolSource,
)
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.app.claim_reviser import ClaimReviser
from nora.app.cognition_agent_runner import CognitionAgentRunner, DreamerAgentRunner
from nora.app.plan_places import PlanPlaces
from nora.app.plugins import plugin_place_search
from nora.app.review_pass import ReviewPass
from nora.app.startup import StartupError
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_lookups import WakeLookups
from nora.app.wake_pass import NamesEntities, WakePassRunner, WakeRooms
from nora.app.wake_poller import Upkeep, WakePoller
from nora.app.wake_rooms import hold_room
from nora.config import Config
from nora.domain.media_join import MediaJoin
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.work_nudges import nudges_of
from nora.infra.sql.written_language import SqlWrittenLanguage
from nora.instructions.dreamer import DreamerInstructions
from nora.instructions.frontmatter import InstructionError
from nora.obs.metrics import Metrics
from nora.policy import Policy


def build_wake(
    cfg: Config, runtime: DreamerRuntime, instructions: DreamerInstructions,
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy, policy: Policy,
    admission: Any, assembler: Any, record_store: SqlRecordStore,
    presence: PresenceReader, documents: DocumentsContextReader | None, document_service: Any,
    screen: Callable[[str], str | None], graph_reads: Any,
    metrics: Metrics, clock: Callable[[], datetime], rosters: Mapping[str, Any], registry: Any,
    content_checks: bool, media_join: MediaJoin | None,
    *, lookup_source: DreamToolSource, positions: PresenceStore | None = None,
    review: tuple[CognitionAgentRunner, str] | None = None, replaying: bool = False,
    asked: Callable[..., memory.AskedToRevise] | None = None,
) -> WakePoller:
    try:
        instructions.for_objective("wake")
    except InstructionError as exc:
        raise StartupError(f"Wake objective error: {exc}") from exc

    def room_for(platform: str, id_: str) -> Room:
        return Room(
            platform=platform, conversation_id=id_, roster_source=rosters.get(platform),
            access=access, self_ids=registry.self_aliases(),
        )

    zone = ZoneInfo(cfg.cognition.timezone)
    written = SqlWrittenLanguage(engine, cfg.doctrine.language_hint)
    floor = WakeRoomFloor(
        policy, access, room_for, SqlTranscriptHistory(engine), record_store, presence, documents,
        screen, display_name=cfg.doctrine.display_name, language=written,
        record_chars=cfg.cognition.record_chars,
        prompt_window=cfg.store.effective_prompt_window, media_join=media_join,
        positions=positions,
    )
    revisions = engine.get_execution_options()["item_registration"].revisions
    graph = graph_reads or memory.wire.graph_read_tools(engine, access, lineage, None, None)
    surface = memory.wire.WakeToolSurface(
        admission, graph, room_for, metrics, content_checks=content_checks,
        offered=memory.wire.WAKE_TOOLS, allowed_operations=memory.wire.WAKE_OPERATIONS, clock=clock,
    )
    _, _, model = cfg.endpoint("dreamer", cfg.dreamer_model())
    runner = build_wake_runner(
        cfg, runtime, instructions, floor, assembler, surface, metrics,
        revisions=revisions, clock=lambda: clock().astimezone(zone), model=model,
        lookups=WakeLookups(
            lookup_source, floor.shared_rooms, document_service if cfg.documents.enabled else None,
            replaying=replaying, direct_rooms=floor.direct_rooms, may_read=floor.may_read,
        ),
        replaying=replaying, acts=memory.wire.act_envelope(engine),
        naming=None if asked is None else memory.wire.entity_naming(
            engine, access, lineage, policy, admission, asked(agent_name="entity-naming"), metrics,
            screen, lambda: instructions.objective_body("name-entities")),
    )
    review_pass = None
    if review is not None:
        judge, judge_model = review
        review_surface = memory.wire.WakeToolSurface(
            admission, graph, room_for, metrics, content_checks=content_checks,
            offered=memory.wire.REVIEW_TOOLS, allowed_operations=("create_claim",),
            allowed_parts=memory.wire.REVIEW_PARTS, clock=clock,
        )
        review_pass = ReviewPass(
            targets=memory.wire.SqlReviewTargets(engine), rooms=floor, assembler=assembler,
            surface=review_surface, admission=admission, agent=judge,
            instructions=instructions, budget=pass_budget(cfg, "review"),
            model=judge_model, revisions=revisions, policy=policy, clock=clock,
            metrics=metrics,
        )
    claims = memory.wire.wake_claims(
        engine, access, lineage, hold_room=functools.partial(hold_room, policy), metrics=metrics)
    # A replay's clock is not the wall's, and its rows are to come from its passes alone.
    upkeep: list[Upkeep] = []
    if asked is not None and cfg.cognition.reviser.enabled and not replaying:
        upkeep.append(ClaimReviser(
            memory.wire.SqlClaimsToRevise(engine), asked(), screen, metrics,
            language=lambda unit, room: written(unit, room, now=clock()),
            pause_seconds=cfg.cognition.reviser.pause_seconds))
    if not replaying and (search := plugin_place_search(cfg)) is not None:
        upkeep.append(PlanPlaces(
            memory.wire.SqlPlansToPlace(engine), search, access.known_refs))
    return WakePoller(
        claims, runner, metrics, clock, config=cfg.cognition, review=review_pass, upkeep=upkeep,
        holds=SqlRoomHolds(engine, work=True), nudges=nudges_of(engine),
    )


def pass_budget(cfg: Config, kind: Literal["cognition", "review"] = "cognition") -> AdaptorBudget:
    """`[dreamer.budgets.<kind>]`: rounds, tokens, output tokens and the wall clock."""
    b = cfg.dreamer.budget_for(kind)
    return AdaptorBudget(
        turns=b.turns, total_tokens=b.total_tokens, output_tokens=b.output_tokens,
        timeout_seconds=b.timeout_seconds,
    )


def build_wake_runner(
    cfg: Config, runtime: DreamerRuntime, instructions: DreamerInstructions, rooms: WakeRooms,
    assembler: Any, surface: memory.wire.WakeToolSurface, metrics: Metrics, *,
    revisions: Callable[[], Mapping[str, str | None]], model: str,
    clock: Callable[[], datetime] | None = None,
    lookups: WakeLookups | None = None, replaying: bool = False,
    acts: memory.ActEnvelope | None = None, naming: NamesEntities | None = None,
) -> WakePassRunner:
    return WakePassRunner(
        rooms=rooms, assembler=assembler, surface=surface, instructions=instructions,
        agent=DreamerAgentRunner(runtime=runtime, metrics=metrics, agent_name="wake",
                                 result_caps=TOOL_RESULT_CAPS, bound_tool_arguments=True),
        budget=pass_budget(cfg),
        model=model, revisions=revisions, clock=clock,
        lookups=lookups, replaying=replaying, acts=acts, naming=naming,
    )
