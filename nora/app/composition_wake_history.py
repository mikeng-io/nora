"""Compose the graph replay command with only its read and wake dependencies."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.access import IdentityAccess
from nora.agent import factory
from nora.agent.dreamer import DreamerRuntime, RegistryToolSource
from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.app.cli import _database_url, _persons, _policy
from nora.app.composition_dreamer import dreamer_model_source
from nora.app.composition_stores import build_doctrine, instructions, managed_identity
from nora.app.composition_wake import build_wake_runner
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_pass import WakePassRunner
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import Config
from nora.domain.blocks import ContextBlock
from nora.domain.ports import Roster
from nora.engagement.self_presence import PresenceReader
from nora.engagement.slot_keys import resolve_slot_room
from nora.engagement.slots import ConversationSlots
from nora.infra.sql import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.item_registration import RuntimeRevisions
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy

REPLAY_PRESENCE_UNAVAILABLE_CAUSE = "transport_state_not_recorded_historically"


class HistoricalRosterSource:
    """Read recorded room membership as it stood at one instant."""

    def __init__(self, engine: AsyncEngine, platform: str, at: datetime) -> None:
        self.platform = platform
        self._engine = engine
        self._at = at

    async def roster(self, *, conversation_id: str) -> Roster:
        async with self._engine.connect() as conn:
            found = await SqlRoomRosterStore.roster_at(
                conn, platform=self.platform, conversation_id=conversation_id, at=self._at,
            )
        return found if found is not None else Roster(available=False)


class WakeHistoryRooms:
    """Replay wake rooms: historical scope with the live WakeRoomFloor read as of now."""

    def __init__(
        self, policy: Policy, access: IdentityAccess, display_name: str, *,
        floor: WakeRoomFloor | None = None,
    ) -> None:
        self._policy = policy
        self._access = access
        self._display_name = display_name
        self._floor = floor

    async def scope(self, claim: memory.WakeClaim) -> tuple[memory.PassScope, bool]:
        room = resolve_slot_room(
            self._policy.rooms(), claim.reading_room, unit=claim.group.unit,
        )
        if room is None or not room.absorbed:
            raise LookupError("Historical wake reading room unavailable")
        direct = bool(room.ids & await self._access.direct_addresses(room.platform))
        return memory.PassScope(
            memory.ReadingRoom(room.platform, room.primary_id),
            room.unit, nora_name=self._display_name,
        ), direct

    async def floor(
        self, claim: memory.WakeClaim, scope: memory.PassScope, now: datetime,
    ) -> tuple[ContextBlock, ...]:
        if self._floor is None:
            raise RuntimeError("Replay wake floor is not wired")
        return await self._floor.floor(claim, scope, now)


def replay_wake_rooms(
    policy: Policy, access: IdentityAccess, engine: AsyncEngine, *,
    display_name: str, record_chars: int = 4000,
    screen: Callable[[str], str | None] = lambda _: None,
) -> WakeHistoryRooms:
    """Build replay wake rooms backed by WakeRoomFloor with as-of readers."""
    def room_for(platform: str, id_: str) -> Room:
        return Room(platform=platform, conversation_id=id_, roster_source=None, access=access)

    def room_at(platform: str, id_: str, at: datetime) -> Room:
        return Room(
            platform=platform, conversation_id=id_,
            roster_source=HistoricalRosterSource(engine, platform, at),
            access=access,
        )

    floor = WakeRoomFloor(
        policy, access, room_for, SqlTranscriptHistory(engine), SqlRecordStore(engine),
        PresenceReader(policy=policy, adapters={}), None, screen,
        display_name=display_name, record_chars=record_chars,
        room_at=room_at,
        presence_unavailable_cause=REPLAY_PRESENCE_UNAVAILABLE_CAUSE,
    )
    return WakeHistoryRooms(policy, access, display_name, floor=floor)


async def _graph_reads(
    stack: AsyncExitStack, cfg: Config, *, inspect: bool,
) -> tuple[Policy, Persons | None, AsyncEngine, IdentityAccess, LineagePolicy]:
    """The policy, persons, engine and scoped access every replay-side read shares."""
    policy = _policy(cfg)
    persons = _persons(cfg) if cfg.identity.backend == "file" else None
    engine = (create_readonly_sql_engine if inspect else create_sql_engine)(_database_url(cfg))
    stack.push_async_callback(engine.dispose)
    managed = await managed_identity(cfg, persons, policy, engine)
    if managed.session is not None:
        stack.push_async_callback(managed.session.close)
    access: IdentityAccess = managed.services.access
    await access.refresh_aliases(ttl_seconds=0)
    return policy, persons, engine, access, LineagePolicy.from_policy(policy, access=access)


async def read_key_days(
    cfg: Config, *, unit: str, room: str, since: datetime, until: datetime,
) -> list[dict[str, Any]]:
    """The reflection key's days over a read-only engine; unreadable days raise ValueError."""
    async with AsyncExitStack() as stack:
        policy, _, engine, access, lineage = await _graph_reads(stack, cfg, inspect=True)
        try:
            days: list[dict[str, Any]] = await memory.wire.key_days(
                engine, access, lineage, policy).days(unit, room, since, until)
            return days
        except memory.RetrievalUnavailableError as exc:
            raise ValueError(f"key days unavailable: {exc}") from exc


@asynccontextmanager
async def replay_dependencies(
    cfg: Config, *, inspect: bool,
) -> AsyncIterator[tuple[memory.wire.SqlReplayReceipts, WakePassRunner | None, int]]:
    async with AsyncExitStack() as stack:
        metrics = Metrics()
        policy, persons, engine, access, lineage = await _graph_reads(
            stack, cfg, inspect=inspect)
        store = memory.wire.replay_receipts(engine, access, lineage, policy)
        if inspect:
            yield store, None, cfg.cognition.batch_max
            return

        corpus = instructions(cfg, metrics).dreamer_instructions
        corpus.for_objective("wake-history")
        base_url, key, model = cfg.endpoint("dreamer", cfg.dreamer_model())
        client = factory.create_client(base_url=base_url, api_key=key)
        stack.push_async_callback(client.close)
        content_checks = cfg.content_checks.enabled
        doctrine = build_doctrine(cfg, content_checks, metrics).doctrine
        runtime = DreamerRuntime(
            models=dreamer_model_source(cfg, cfg.llm, model, client),
            metrics=metrics,
            tools=RegistryToolSource(
                registry=ToolRegistry(
                    content_checks=content_checks,
                    transit=None, parking=None, street_parking=None,
                ),
                store=None, persons=persons, metrics=metrics, access=access,
            ),
            retry=factory.build_retry_policy(timeout_seconds=cfg.llm.timeout_seconds),
        )
        guard = LeakGuard(doctrine, cfg.doctrine.canary)
        slots = ConversationSlots(maxlen=1, spawn=asyncio.create_task, policy=policy)
        admission = memory.wire.admission(
            engine, persons, policy, guard,
            content_checks=content_checks, room_slots=WakeRoomSlots(policy, slots), access=access,
        )
        room_for: Callable[[str, str], Room] = lambda platform, room: Room(  # noqa: E731
            platform=platform, conversation_id=room, roster_source=None, access=access,
        )
        surface = memory.wire.WakeToolSurface(
            admission, memory.wire.graph_read_tools(engine, access, lineage, None, None),
            room_for, metrics, content_checks=content_checks,
            offered=memory.wire.WAKE_HISTORY_TOOLS, allowed_operations=memory.wire.WAKE_OPERATIONS,
        )
        revisions = RuntimeRevisions(cfg.model_dump(), policy, persons)
        rooms = replay_wake_rooms(
            policy, access, engine, display_name=cfg.doctrine.display_name,
            record_chars=cfg.cognition.record_chars,
            screen=lambda text: (
                scan_reply(text, content_checks=content_checks) or guard.check(text)
            ),
        )
        wake = build_wake_runner(
            cfg, runtime, corpus, rooms,
            memory.wire.pass_assembler(engine, access, lineage, None, None), surface, metrics,
            revisions=revisions.current, model=model, occasion="wake_history",
        )
        yield store, wake, cfg.cognition.batch_max


@asynccontextmanager
async def row_reader(
    cfg: Config, database_url: str,
) -> AsyncIterator[tuple[AsyncEngine, memory.wire.SqlGraphQueryEngine, LineagePolicy]]:
    """A read-only graph reader over the database at `database_url`, for the replay's scorer."""
    async with AsyncExitStack() as stack:
        policy = _policy(cfg)
        persons = _persons(cfg) if cfg.identity.backend == "file" else None
        engine = create_readonly_sql_engine(database_url)
        stack.push_async_callback(engine.dispose)
        managed = await managed_identity(cfg, persons, policy, engine)
        if managed.session is not None:
            stack.push_async_callback(managed.session.close)
        access: IdentityAccess = managed.services.access
        await access.refresh_aliases(ttl_seconds=0)
        lineage = LineagePolicy.from_policy(policy, access=access)
        yield engine, memory.wire.graph_query_engine(engine, access, lineage), lineage
