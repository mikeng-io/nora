"""The operator's correction of a lesson, written with its record in one transaction."""

from __future__ import annotations

from dataclasses import replace

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.graph_writes import lock_lessons
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.lessons import lessons_on
from nora.memory.adapters.memory_intake import find_operation, held_operation, write_operation
from nora.memory.adapters.write_engine import SqlGraphWriteEngine
from nora.memory.domain.admission import Refusal, decide_admission
from nora.memory.domain.admission_ports import AdmissionWriteRefusedError
from nora.memory.domain.admission_proposals import ResolvedReferences, Retire, Scope
from nora.memory.domain.lessons import lesson_revision, retirement_id
from nora.memory.domain.operations import (
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationWrite,
)
from nora.memory.domain.operator_changes import operator_pass


class SqlLessonRetiring:
    """`LessonRetiring` in Postgres, by admission's own rules for what the operator retires."""

    def __init__(
        self, engine: AsyncEngine, rows: SqlAdmissionRows, writes: SqlGraphWriteEngine,
    ) -> None:
        self._engine = engine
        self._rows = rows
        self._writes = writes

    async def retire_lesson(self, record: MemoryOperationIn, *, seen: str) -> MemoryOperationWrite:
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            try:
                written = await self._retire_in(conn, record, seen)
                if written.status != "written":
                    return written  # Whatever was written is rolled back below.
                try:
                    await trans.commit()
                except Exception as exc:
                    raise MemoryCommitUncertainError("correction commit unknown") from exc
                return written
            finally:
                if trans.is_active:
                    await trans.rollback()

    async def _retire_in(
        self, conn: AsyncConnection, record: MemoryOperationIn, seen: str,
    ) -> MemoryOperationWrite:
        unit, subject = record.unit, record.subject
        # What it says and cites changes under the unit's locks, what came of it under its own.
        await lock_claim_unit(conn, unit)
        await lock_lessons(conn, unit)
        await conn.execute(sa.select(CLAIM.c.id).where(
            CLAIM.c.unit == unit, CLAIM.c.id == subject).with_for_update())
        existing = await find_operation(conn, record.actor, record.id)
        if existing is not None:
            return held_operation(existing, record.digest)
        found = await lessons_on(conn, (unit,), state="live", id_=subject)
        if not found:
            return await write_operation(
                conn, replace(record, outcome="rejected", reason="no_such_lesson"))
        if (now := lesson_revision(found[0])) != seen:
            return await write_operation(conn, replace(
                record, outcome="rejected", reason="stale_revision", revision=now))
        context = operator_pass(unit, record.id)
        decided = decide_admission(
            Retire(
                id=retirement_id(record.id), base=subject, basis="inferred",
                scope=Scope(unit, exposure=None), reasoning="deduced", confidence="high",
                expected_kind="claim"),
            context, (subject,), await self._rows.on(conn, unit, subject),
            ResolvedReferences({}, {}))
        if isinstance(decided, Refusal):
            raise AdmissionWriteRefusedError(decided)
        await self._writes.persist_admitted_proposal(decided, context, within=conn)
        return await write_operation(conn, record)
