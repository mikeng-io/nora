"""Run deterministic nightly checks in DQ_CHECKS order and isolate failures by check. A raising
check reports `error`, distinct from `fail`: it reached no verdict. A check whose rows are not
there to compare returns not_applicable rather than a misleading zero."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Sequence
from itertools import combinations
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.assess import DqCheckResult
from nora.infra.sql.schema import PRESENCE_STAYS

__all__ = [
    "cross_room_duplicate_events",
    "rollup_rebuild_divergence",
    "run_deterministic_checks",
]

_SAMPLE_LIMIT = 5


def _sample(keys: Sequence[str]) -> tuple[str, ...]:
    return tuple(keys[:_SAMPLE_LIMIT])


async def cross_room_duplicate_events(conn: AsyncConnection) -> DqCheckResult:
    """Pairs of open intentions of the same unit, held from different rooms, whose
    events overlap in time and name the same saved place: likely one happening.
    Candidates are listed for the operator, never merged."""
    wire = importlib.import_module("nora.memory").wire
    pairs = [
        f"{one.graph_id}/{other.graph_id}"
        for one, other in combinations(await wire.open_events(conn), 2)
        if one.unit == other.unit and None not in (one.room, other.room)
        and one.room != other.room and one.saved_places & other.saved_places
        and one.overlaps(other)
    ]
    if not pairs:
        return DqCheckResult(check="cross_room_duplicate_events", status="ok")
    return DqCheckResult(
        check="cross_room_duplicate_events", status="fail", failing=len(pairs),
        sample=_sample(pairs),
        detail="same unit, different rooms, overlapping time, same saved place",
    )


async def rollup_rebuild_divergence(
    conn: AsyncConnection, *, build_a: int | None, build_b: int | None,
    since_ms: int, through_ms: int,
) -> DqCheckResult:
    """Compare stays at the same watermark because even one differing row fails equivalence."""
    if build_a is None or build_b is None:
        return DqCheckResult(
            check="rollup_rebuild_divergence", status="not_applicable",
            detail="no second build was rebuilt this run (opt-in, 25-rollup.md §2's cost caveat)",
        )
    def _select(build_id: int) -> sa.Select[Any]:
        return sa.select(
            PRESENCE_STAYS.c.subject_id, PRESENCE_STAYS.c.started_ts,
            PRESENCE_STAYS.c.ended_ts, PRESENCE_STAYS.c.place_id,
        ).where(
            PRESENCE_STAYS.c.build_id == build_id,
            PRESENCE_STAYS.c.started_ts >= since_ms,
            PRESENCE_STAYS.c.started_ts < through_ms,
        )

    rows_a = {tuple(r) for r in await conn.execute(_select(build_a))}
    rows_b = {tuple(r) for r in await conn.execute(_select(build_b))}
    diff = rows_a ^ rows_b
    if not diff:
        return DqCheckResult(check="rollup_rebuild_divergence", status="ok")
    sample = [str(row) for row in list(diff)[:_SAMPLE_LIMIT]]
    return DqCheckResult(
        check="rollup_rebuild_divergence", status="fail", failing=len(diff),
        sample=tuple(sample),
        detail=f"stays differ between build {build_a} and rebuild {build_b}",
    )


async def _isolated(check: str, awaitable: Awaitable[DqCheckResult]) -> DqCheckResult:
    """Contain query failures within one check so other results remain available."""
    try:
        return await awaitable
    except Exception as exc:  # noqa: BLE001 - isolate any check's failure, by design
        return DqCheckResult(
            check=check, status="error",
            detail=f"{type(exc).__name__}: {exc}",
        )


async def run_deterministic_checks(
    conn: AsyncConnection, *,
    rollup_builds: tuple[int, int] | None = None,
    rollup_window_ms: tuple[int, int] = (0, 0),
) -> tuple[DqCheckResult, ...]:
    """Every check `nora.domain.assess.DQ_CHECKS` names, in that order, each
    run through `_isolated`."""
    build_a, build_b = rollup_builds if rollup_builds else (None, None)
    since_ms, through_ms = rollup_window_ms
    return (
        await _isolated(
            "cross_room_duplicate_events", cross_room_duplicate_events(conn),
        ),
        await _isolated("rollup_rebuild_divergence", rollup_rebuild_divergence(
            conn, build_a=build_a, build_b=build_b,
            since_ms=since_ms, through_ms=through_ms,
        )),
    )
