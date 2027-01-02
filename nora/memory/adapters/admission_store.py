"""Read what admission decides by, from the shared graph store."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
)
from nora.infra.sql.cognitive_graph_store import (
    SqlCognitiveGraph,
)
from nora.memory.adapters.admission_rows import GRAPH_TABLES, SqlAdmissionRows
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.condition_sources import ConditionSources
from nora.memory.adapters.first_hand import repeated
from nora.memory.adapters.matters import matters_like
from nora.memory.adapters.offer_holder import waits_on_offer
from nora.memory.adapters.query_engine_ranges import said_next
from nora.memory.adapters.review_grades import check_grade
from nora.memory.adapters.skill_reads import skill_deeds, skill_inventory
from nora.memory.adapters.write_engine import SqlGraphWriteEngine, _lesson_inventory, _serialize
from nora.memory.domain.admission import Admitted
from nora.memory.domain.admission_ports import (
    AdmissionUnavailableError,
    LessonChecker,
    NewMatter,
)
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    PassContext,
    RowFacts,
)
from nora.memory.domain.conditions import ItemMatch
from nora.memory.domain.lesson_admission import LessonInventory
from nora.memory.domain.sightings import SightingConsent
from nora.memory.domain.skill_admission import (
    DeedRecord,
    SkillInventory,
)


class SqlAdmissionStore:
    def __init__(
        self, rows: SqlAdmissionRows, graph: SqlCognitiveGraph, engine: AsyncEngine,
        *, zone: ZoneInfo, lesson_checker: LessonChecker | None = None,
        consent: SightingConsent | None = None, support: SqlClaimSupport | None = None,
    ) -> None:
        self._rows = rows
        self._engine = engine
        self._zone = zone
        self.writes = SqlGraphWriteEngine(
            engine, graph, zone=zone, lesson_checker=lesson_checker, consent=consent,
            support=support)

    async def read(self, unit: str, ids: frozenset[str]) -> Mapping[str, RowFacts]:
        return await self._rows.read(unit, ids)

    async def said_next(self, unit: str, ids: Collection[str]) -> frozenset[str]:
        try:
            async with self._engine.connect() as conn:
                return await said_next(conn, unit, ids)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def repeated(self, context: PassContext, shown: set[str], row: Admitted,
                       rooms: set[str]) -> list[RowFacts]:
        try:
            async with self._engine.connect() as conn:
                ids = await repeated(
                    conn, context.unit, shown, _serialize(row, context)[0], rooms,
                    {link.target for link in row.links if link.type == "cites"})
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        facts = await self.read(context.unit, ids) if ids else {}
        if not ids <= facts.keys():  # Withdrawn or forgotten since: nobody can say whose it is.
            raise AdmissionUnavailableError(commit_uncertain=False)
        return [facts[key] for key in ids]

    async def matters_like(
        self, unit: str, at: datetime | None, matter: NewMatter,
    ) -> Mapping[str, RowFacts]:
        try:
            async with self._engine.connect() as conn:
                ids = await matters_like(conn, unit, at, matter, self._zone)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        rows = await self.read(unit, frozenset(ids))
        return {id_: rows[id_] for id_ in ids if id_ in rows}

    async def waits_on_offer(self, unit: str, intention: str) -> bool:
        try:
            async with self._engine.connect() as conn:
                return await waits_on_offer(conn, unit, intention)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def lesson_inventory(self, unit: str) -> LessonInventory:
        clock = self._engine.get_execution_options().get("semantic_clock")
        try:
            async with self._engine.connect() as conn:
                return await _lesson_inventory(conn, unit, clock() if clock is not None else None)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def skill_inventory(self, unit: str) -> SkillInventory:
        clock = self._engine.get_execution_options().get("semantic_clock")
        try:
            async with self._engine.connect() as conn:
                return await skill_inventory(conn, unit, clock() if clock is not None else None)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def skill_deeds(
        self, unit: str, ids: tuple[str, ...], at: datetime | None,
    ) -> Mapping[str, DeedRecord]:
        clock = self._engine.get_execution_options().get("semantic_clock")
        now = at or (clock() if clock is not None else datetime.now(UTC))
        try:
            async with self._engine.connect() as conn:
                return await skill_deeds(conn, unit, ids, now)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def check_grade(self, unit: str, proposal: CreateClaim) -> None:
        """Raise what the write would refuse this grade for. It keeps no lock or write."""
        try:
            async with self._engine.connect() as conn:
                await check_grade(conn, unit=unit, proposal=proposal)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def recorded(self, unit: str, intention: str, condition: ItemMatch) -> bool:
        """Whether any source records what this item match waits for, as the matcher reads it."""
        try:
            async with self._engine.connect() as conn:
                return bool(await ConditionSources(conn).items(
                    {"unit": unit, "id": intention}, condition))
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def confirmed(
        self, context: PassContext, graph_id: str, witness: str | None,
    ) -> bool:
        # A close updates an existing intention. Only its named witness proves the effect.
        match: sa.Select | sa.CompoundSelect
        if witness is not None:
            match = sa.select(EDGE.c.id).where(
                EDGE.c.unit == context.unit, EDGE.c.src_id == graph_id,
                EDGE.c.dst_id == witness, EDGE.c.type == "closed_by", EDGE.c.state == "live",
            )
        else:
            match = sa.union_all(*(
                sa.select(table.c.id).where(
                    table.c.unit == context.unit, table.c.id == graph_id,
                    table.c["pass"] == context.pass_id, table.c.occasion == context.occasion,
                ) for table in GRAPH_TABLES.values()
            ))
        try:
            async with self._engine.connect() as conn:
                return await conn.scalar(match) is not None
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=True) from exc
