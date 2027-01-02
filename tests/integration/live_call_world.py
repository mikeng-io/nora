"""Live calls on real Postgres, for the tests of the pass and of the whole path of a call: the live
pass over one Nora process of `portal_world`. Generated placeholders."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
)
from nora.domain.values import now_utc
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.live import LiveCall, LivePasses, Opening
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.spoken_lines import SqlSpokenLines
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import wire as memory_wire
from nora.memory.adapters.act_store import recover_pass_stimuli
from nora.obs.metrics import Metrics
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.integration.portal_world import (
    PERSON,
    UNIT,
    Echo,
    Process,
    World,
    build_world,
    process,
)


@dataclass
class Calls:
    world: World
    passes: LivePasses
    metrics: Metrics
    #: The process whose called turns answer what a call asks for.
    nora: Process
    may: dict[str, bool | None] = field(default_factory=dict)

    async def open(self, person: str = PERSON) -> tuple[LiveCall, Opening]:
        return await self.passes.open(person)

    async def rows(self, table: sa.Table, *order: Any) -> list[dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            found = await conn.execute(sa.select(table).where(table.c.unit == UNIT)
                                       .order_by(*order))
            return [dict(row) for row in found.mappings()]

    async def stimuli(self) -> list[dict[str, Any]]:
        return [row for row in await self.rows(GRAPH_STIMULUS) if row["kind"] != "episode"]

    async def recover(self, *, after: timedelta = timedelta(hours=1)) -> None:
        async with self.world.engine.begin() as conn:
            await recover_pass_stimuli(conn, datetime.now(UTC) + after, UNIT)


@asynccontextmanager
async def live_calls(
    clean_pg_url: str, tmp_path: Path, *, zone: ZoneInfo = HONG_KONG,
    clock: Callable[[], datetime] = now_utc,
) -> AsyncIterator[Calls]:
    world = await build_world(clean_pg_url, tmp_path)
    metrics, access, records = Metrics(), world.access(), world.record_store()
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    reads = (access, lineage)
    tools = memory_wire.graph_read_tools(world.engine, *reads, FakeQueryEmbedder(), None,
                                         zone=HONG_KONG)
    history = SqlTranscriptHistory(world.engine)
    running = process(world, Echo())
    may: dict[str, bool | None] = {PERSON: True}

    async def may_call(person: str) -> bool | None:
        return may.get(person, False)

    yield Calls(world, LivePasses(
        access=access, policy=world.policy,
        assembler=running.runner._engagement._context,
        graph=EngagementGraph(access, memory_wire.message_graph_ids(world.engine, *reads,
                                                                    zone=HONG_KONG),
                              memory_wire.pass_assembler(
                                  world.engine, *reads, FakeQueryEmbedder(), None, zone=HONG_KONG)),
        registry=ToolRegistry(
                    zone=HONG_KONG,
                    collaborators=ToolCollaborators(
                        memory=MemoryDeps(graph_retrieval=tools, engagement_graph_retrieval=tools),
                        runtime=RuntimeDeps(display_name="Nora", content_checks=False),
                    ),
                ),
        doctrine=world.doctrine, records=records, portal_lines=history,
        lines=SqlSpokenLines(records, world.engine, nora_sender="nora"),
        holds=SqlRoomHolds(world.engine), metrics=metrics, canary=world.cfg.doctrine.canary,
        display_name="Nora", model="fixture-live", context_window=30, may_call=may_call,
        zone=zone, clock=clock,
    ), metrics, running, may)
    await running.close()
