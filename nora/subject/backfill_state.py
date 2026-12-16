"""What a backfill keeps in its clone: the window cursor, partial wakes, recovery and cutover.

Both tables live in the write clock's schema, already in the clone's restore inventory.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.ticks import due_tick_of_at, tick_start_ms
from nora.infra.sql.cognitive_graph_schema import (
    DEBRIEF_OBLIGATION,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.metadata import METADATA
from nora.subject.eval_evidence import EvidenceError

_STATE = sa.MetaData(schema="nora_eval_clock")
CURSOR = sa.Table(
    "backfill_cursor", _STATE,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("since", sa.DateTime(timezone=True), nullable=False),
    sa.Column("closed_until", sa.DateTime(timezone=True), nullable=False),
)
PARTIAL = sa.Table(
    "backfill_partial", _STATE,
    sa.Column("unit", sa.Text, primary_key=True),
    sa.Column("pass_id", sa.Text, primary_key=True),
    sa.Column("stimuli", JSONB, nullable=False),
    sa.Column("cause", sa.Text, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("resolution", sa.Text),
    sa.Column("resolved_at", sa.DateTime(timezone=True)),
)
#: Logs of what a pass read, not what it wrote.
_PASS_LOGS = frozenset({"tool_call_log", "computer_events"})
_C, _D = GRAPH_STIMULUS_CLAIM.c, DEBRIEF_OBLIGATION.c


async def ensure_state(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS nora_eval_clock"))
        await conn.run_sync(lambda sync: _STATE.create_all(sync, checkfirst=True))


async def unsettled_units(engine: AsyncEngine, unit: str) -> list[str]:
    """Units other than `unit` left mid-wake (a claim in flight) or waiting on a partial ruling.

    Their released, parked and pending work is settled: `unit`'s run never touches it.
    """
    async with engine.connect() as conn:
        found = set(await conn.scalars(sa.select(_C.unit).distinct().where(
            _C.unit != unit, _C.claimant == "wake", _C.state == "claimed")))
        found |= set(await conn.scalars(sa.select(PARTIAL.c.unit).distinct().where(
            PARTIAL.c.unit != unit, PARTIAL.c.resolution.is_(None))))
    return sorted(found)


async def saved_since(engine: AsyncEngine, unit: str) -> datetime | None:
    """The `--since` the unit's cursor was written for, so a resume needs no repeat of it."""
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(CURSOR.c.since).where(CURSOR.c.unit == unit))


async def resume_at(
    engine: AsyncEngine, unit: str, since: datetime,
) -> tuple[datetime, datetime]:
    """The exact closed boundary to continue from, and the semantic instant to start at.

    The clock starts at the boundary, or after the unit's latest wake claim.
    """
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(CURSOR).where(CURSOR.c.unit == unit))).first()
        claimed = await conn.scalar(sa.select(sa.func.max(_C.claimed)).where(
            _C.unit == unit, _C.claimant == "wake"))
    if row is not None and row.since != since:
        raise EvidenceError("the clone's cursor was written for another --since")
    boundary = row.closed_until if row is not None else since
    return boundary, boundary if claimed is None else max(boundary, claimed)


async def require_no_future_debriefs(engine: AsyncEngine, unit: str, start: datetime) -> None:
    """Refuse a replay from `start` while `unit` holds an unsettled debrief created after it."""
    async with engine.connect() as conn:
        found = int(await conn.scalar(sa.select(sa.func.count()).where(
            _D.unit == unit, _D.state != "settled", _D.created > start)) or 0)
    if found:
        raise SystemExit(
            f"refusing: unit {unit!r} has {found} unsettled debrief obligation(s) created after "
            f"{start.isoformat()}; replaying from there would settle them with later evidence")


async def close_window(engine: AsyncEngine, unit: str, since: datetime, until: datetime) -> None:
    async with engine.begin() as conn:
        await conn.execute(pg_insert(CURSOR).values(
            unit=unit, since=since, closed_until=until,
        ).on_conflict_do_update(index_elements=[CURSOR.c.unit], set_={"closed_until": until}))


def pass_writes() -> tuple[sa.Table, ...]:
    """Every table a pass writes under its own pass id (read logs excluded)."""
    return tuple(sorted((t for t in METADATA.tables.values()
                         if "pass" in t.c and "unit" in t.c and t.name not in _PASS_LOGS),
                        key=lambda t: t.name))


async def wrote(conn: Any, unit: str, pass_id: str) -> bool:
    """Whether `pass_id` left any row of its own."""
    return bool(await conn.scalar(sa.select(sa.or_(
        *(sa.exists().where(t.c.unit == unit, t.c["pass"] == pass_id) for t in pass_writes()),
        sa.exists().where(_D.unit == unit, _D.pass_id == pass_id),
    ))))


async def _park_partial(conn: Any, unit: str, pass_id: str, cause: str, now: datetime) -> int:
    """Park a written-then-failed pass's claims and record it, in the caller's transaction."""
    keys = (await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
        _C.unit == unit, _C.claimant == "wake", _C.pass_id == pass_id, _C.state == "claimed",
    ).values(state="parked", settled=now).returning(_C.kind, _C.graph_id, _C.occurrence))).all()
    await conn.execute(pg_insert(PARTIAL).values(
        unit=unit, pass_id=pass_id, cause=cause, recorded_at=now,
        stimuli=[{"kind": k, "graph_id": g, "occurrence": o} for k, g, o in keys],
    ).on_conflict_do_nothing())
    return len(keys)


@dataclass(frozen=True, slots=True)
class Recovered:
    partial: int
    released: int
    unparked: int


async def recover(engine: AsyncEngine, unit: str, now: datetime) -> Recovered:
    """Settle what a dead process left: a claimed wake that wrote becomes a partial (parked
    and recorded), one that wrote nothing is released to run again. Other parked wakes and
    debriefs are released for another attempt; the caller bounds how often.
    """
    partial = released = 0
    async with engine.begin() as conn:
        passes = (await conn.scalars(sa.select(_C.pass_id).distinct().where(
            _C.unit == unit, _C.claimant == "wake", _C.state == "claimed"))).all()
        for pass_id in passes:
            if await wrote(conn, unit, pass_id):
                await _park_partial(conn, unit, pass_id, "killed", now)
                partial += 1
            else:
                await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                    _C.unit == unit, _C.claimant == "wake", _C.pass_id == pass_id,
                    _C.state == "claimed",
                ).values(state="released", settled=now))
                released += 1
        recorded = sa.select(PARTIAL.c.pass_id).where(PARTIAL.c.unit == unit)
        unparked = (await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
            _C.unit == unit, _C.claimant == "wake", _C.state == "parked",
            _C.pass_id.not_in(recorded),
        ).values(state="released", attempts=0, settled=now))).rowcount
        unparked += (await conn.execute(sa.update(DEBRIEF_OBLIGATION).where(
            _D.unit == unit, _D.state == "parked",
        ).values(state="pending", attempts=0))).rowcount
    return Recovered(partial, released, unparked)


async def unresolved(engine: AsyncEngine, unit: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(PARTIAL).where(
            PARTIAL.c.unit == unit, PARTIAL.c.resolution.is_(None),
        ).order_by(PARTIAL.c.recorded_at, PARTIAL.c.pass_id))).mappings().all()
    return [{"pass_id": r["pass_id"], "cause": r["cause"], "stimuli": r["stimuli"]}
            for r in rows]


async def resolve(
    engine: AsyncEngine, unit: str, *, accept: Collection[str], rerun: Collection[str],
    now: datetime,
) -> list[dict[str, str]]:
    """Apply the operator's rulings: accept closes the partial's claims, rerun releases them."""
    done: list[dict[str, str]] = []
    async with engine.begin() as conn:
        rulings = [*((p, "accepted", "closed") for p in accept),
                   *((p, "rerun", "released") for p in rerun)]
        for pass_id, ruling, state in rulings:
            hit = (await conn.execute(sa.update(PARTIAL).where(
                PARTIAL.c.unit == unit, PARTIAL.c.pass_id == pass_id,
                PARTIAL.c.resolution.is_(None),
            ).values(resolution=ruling, resolved_at=now))).rowcount
            if not hit:
                raise EvidenceError(f"no unresolved partial wake {pass_id!r} in unit {unit!r}")
            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                _C.unit == unit, _C.claimant == "wake", _C.pass_id == pass_id,
                _C.state == "parked",
            ).values(state=state, attempts=0, settled=now))
            done.append({"pass_id": pass_id, "resolution": ruling})
    return done


async def partials(engine: AsyncEngine, unit: str) -> list[dict[str, Any]]:
    """Every partial wake of the unit with its ruling, for the final summary."""
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            PARTIAL.c.pass_id, PARTIAL.c.cause, PARTIAL.c.resolution,
        ).where(PARTIAL.c.unit == unit).order_by(PARTIAL.c.recorded_at))).mappings().all()
    return [dict(r) for r in rows]


class PartialSettle:
    """Park and record a failed pass that already wrote, so the run stops instead of rerunning."""

    def __init__(self, store: Any, engine: AsyncEngine) -> None:
        self._store, self._engine = store, engine

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def settle(self, claim: Any, outcome: Any, now: datetime) -> int:
        if outcome.state == "failed":
            async with self._engine.begin() as conn:
                if await wrote(conn, claim.group.unit, claim.pass_id):
                    return await _park_partial(
                        conn, claim.group.unit, claim.pass_id, outcome.cause, now)
        settled: int = await self._store.settle(claim, outcome, now)
        return settled


def _claimable_past(unit: str, at: datetime) -> sa.Select:
    s, i = GRAPH_STIMULUS.c, INTENTION.c
    match = sa.and_(_C.unit == s.unit, _C.kind == s.kind, _C.graph_id == s.graph_id,
                    _C.occurrence == s.occurrence, _C.claimant == "proactive")
    return sa.select(s.unit, s.kind, s.graph_id, s.occurrence).select_from(
        GRAPH_STIMULUS.join(INTENTION, (i.unit == s.unit) & (i.id == s.graph_id))
        .outerjoin(GRAPH_STIMULUS_CLAIM, match),
    ).where(
        s.unit == unit, s.kind == "intention_due", s.eligible_at < at,
        i.state == "open", visible_to_reads(INTENTION),
        sa.or_(_C.state.is_(None), _C.state.in_(("released", "parked", "claimed"))),
    )


def publish_boundary(at: datetime) -> datetime:
    """The tick boundary at or after `at`: publishing there never rounds a due time down."""
    return datetime.fromtimestamp(tick_start_ms(due_tick_of_at(at)) / 1000, UTC)


async def finalize(engine: AsyncEngine, unit: str, at: datetime) -> dict[str, int]:
    """At cutover `at`, publish `unit`'s reminders due through it, then close each past one
    as history without delivery; success requires none left claimable.
    """
    import nora.memory as memory

    boundary = publish_boundary(at)
    await memory.wire.graph_clock(engine, lambda: boundary).run_once(unit=unit)
    s = GRAPH_STIMULUS.c
    async with engine.begin() as conn:
        past = (await conn.execute(_claimable_past(unit, at))).all()
        if past:
            pass_id = f"backfill-finalize:{at.isoformat()}"
            await conn.execute(pg_insert(GRAPH_STIMULUS_CLAIM).values([
                {"unit": r.unit, "kind": r.kind, "graph_id": r.graph_id,
                 "occurrence": r.occurrence, "claimant": "proactive", "state": "closed",
                 "claimed": at, "settled": at, "pass_id": pass_id} for r in past
            ]).on_conflict_do_update(
                index_elements=[_C.unit, _C.kind, _C.graph_id, _C.occurrence, _C.claimant],
                set_={"state": "closed", "settled": at, "pass_id": pass_id}))
        left = (await conn.execute(_claimable_past(unit, at))).all()
        if left:
            raise EvidenceError(f"finalize left {len(left)} past reminder occurrences claimable")
        future = await conn.scalar(sa.select(sa.func.count()).where(
            s.unit == unit, s.kind == "intention_due", s.eligible_at >= at))
    return {"closed_as_history": len(past), "kept_future": int(future or 0)}
