"""Check the settled result against the catch-up's invariants, on the result alone.

Each check is a count that must be zero, or equal to the settle's plan. Production's own tables are
checked by the runbook's digest of the dump against the result, so this reads only what the
catch-up wrote or derived. It writes nothing: the trial gap run and recount are rolled back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.aggregate_writes import COMPUTED_TABLES
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGES, METADATA, ROLLUP_BUILD
from nora.memory.adapters.cutover_settle import (
    WRITER,
    SettleInputs,
    recount_claims,
    settle_finished,
)
from nora.subject.window_mark import mark_gap


@dataclass(frozen=True, slots=True)
class CheckReport:
    """Every count by name. The result passes when `failures` is empty."""

    counts: Mapping[str, int]
    failures: tuple[str, ...]


async def check_settled(engine: AsyncEngine, inputs: SettleInputs, *, owed: int) -> CheckReport:
    """`owed` is the number of intentions the settle's plan owed production's reminders."""
    async with engine.connect() as conn:
        counts = {
            "unfinished_settle": int(not await settle_finished(conn)),
            "simulated_clock": await _count(conn, sa.text(
                "SELECT count(*) FROM pg_namespace WHERE nspname = 'nora_eval_clock'")),
            "hidden_messages_searchable": await _hidden_searchable(conn),
            "other_speakers": await _speakers(conn, INTENTION.c.writer != WRITER),
            "owed_mismatch": abs(await _speakers(conn, INTENTION.c.writer == WRITER) - owed),
            "claimable_before_stop": await _claimable_before(conn, inputs.stop),
            "claimed_wakes": await _count(conn, sa.select(sa.func.count()).where(
                GRAPH_STIMULUS_CLAIM.c.state == "claimed")),
            "cited_only_in_old_builds": await _cited_only_in_old_builds(conn),
        }
    counts["broken_constraints"] = await _broken_constraints(engine)
    counts["stale_support"] = await _stale_support(engine)
    counts["gap_unmarked"] = await _gap_unmarked(engine, inputs, inputs.backfill_began)
    return CheckReport(counts, tuple(sorted(name for name, n in counts.items() if n)))


async def _count(conn: AsyncConnection, statement: sa.Executable) -> int:
    return int(await conn.scalar(statement) or 0)


async def _broken_constraints(engine: AsyncEngine) -> int:
    """Validate each constraint left NOT VALID, which the import's rows bypassed. Rolled back."""
    broken = 0
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            pending = (await conn.execute(sa.text(
                "SELECT conrelid::regclass::text, conname FROM pg_constraint"
                " WHERE NOT convalidated ORDER BY 1, 2",
            ))).tuples().all()
            quote = conn.dialect.identifier_preparer.quote
            for table, name in pending:
                savepoint = await conn.begin_nested()
                try:
                    await conn.exec_driver_sql(
                        f"ALTER TABLE {table} VALIDATE CONSTRAINT {quote(name)}",
                    )
                    await savepoint.commit()
                except sa.exc.DBAPIError:
                    await savepoint.rollback()
                    broken += 1
        finally:
            await transaction.rollback()
    return broken


async def _hidden_searchable(conn: AsyncConnection) -> int:
    g, m = GRAPH_SEARCH.c, MESSAGES.c
    return await _count(conn, sa.select(sa.func.count()).select_from(GRAPH_SEARCH).join(
        MESSAGES, (m.unit == g.unit) & (m.graph_id == g.graph_id),
    ).where(m.hidden_at.is_not(None)))


async def _speakers(conn: AsyncConnection, writer: sa.ColumnElement[bool]) -> int:
    """Open intentions that choose their moment: only the reminders' may speak first."""
    i = INTENTION.c
    return await _count(conn, sa.select(sa.func.count()).where(
        i.state == "open", i.delivery_mode == "choose_moment", visible_to_reads(INTENTION), writer,
    ))


async def _claimable_before(conn: AsyncConnection, stop: datetime) -> int:
    """A due stimulus from before the stop that an open head of the finished copy could claim."""
    s, i, c = GRAPH_STIMULUS.c, INTENTION.c, GRAPH_STIMULUS_CLAIM.c
    # The proactive claim's own conditions: an open, visible head and no claim held.
    held = sa.and_(*(c[key] == s[key] for key in ("unit", "kind", "graph_id", "occurrence")),
                   c.claimant == "proactive")
    return await _count(conn, sa.select(sa.func.count()).select_from(GRAPH_STIMULUS.join(
        INTENTION, (i.unit == s.unit) & (i.id == s.graph_id),
    ).outerjoin(GRAPH_STIMULUS_CLAIM, held)).where(
        s.kind == "intention_due", s.eligible_at <= stop, i.state == "open", i.writer != WRITER,
        visible_to_reads(INTENTION), sa.or_(c.state.is_(None), c.state == "released"),
    ))


async def _stale_support(engine: AsyncEngine) -> int:
    """Claims whose evidence changed after the settle counted it. Rolled back."""
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            _, changed = await recount_claims(conn, engine)
        finally:
            await transaction.rollback()
    return changed


async def _cited_only_in_old_builds(conn: AsyncConnection) -> int:
    """Cited rows registered as live that the current build lacks: their beliefs can't be read."""
    r, e, b = REGISTRY.c, EDGE.c, ROLLUP_BUILD.c
    current = sa.select(b.id).where(b.status == "current")
    left = 0
    for name in COMPUTED_TABLES:
        c = METADATA.tables[name].c
        left += await _count(conn, sa.select(sa.func.count()).where(
            r.table_name == name, r.state == "live",
            sa.exists().where(e.unit == r.unit, e.dst_id == r.id, e.state == "live"),
            ~sa.exists().where(c.unit == r.unit, c.graph_id == r.id, c.state == "live",
                               c.build_id.in_(current)),
        ))
    return left


async def _gap_unmarked(
    engine: AsyncEngine, inputs: SettleInputs, began: Mapping[str, datetime],
) -> int:
    """What a second gap run would still raise. Rolled back."""
    raised = 0
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            for unit, since in sorted(began.items()):
                marked = await mark_gap(
                    conn, engine, unit=unit, since=since, registration=inputs.registration,
                    self_ids=inputs.self_ids, opted_out=inputs.opted_out,
                )
                raised += sum(marked.values())
        finally:
            await transaction.rollback()
    return raised
