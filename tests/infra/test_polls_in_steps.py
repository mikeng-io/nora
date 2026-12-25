"""A circle was read without a break wherever its good polls are no further apart than the gap."""

from __future__ import annotations

import random
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.past_days import EpisodeTarget
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.memory.wire import SqlPastDays

BEGIN, GAP = 1_790_000_000_000, 900_000
END = BEGIN + 60 * GAP
GOOD = ("presence", "poll", "ok", False)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


def _unbroken(moments: list[int]) -> tuple[tuple[int, int], ...]:
    spans: list[tuple[int, int]] = []
    for at in sorted(moments):
        if spans and at - spans[-1][1] <= GAP:
            spans[-1] = (spans[-1][0], at)
        else:
            spans.append((at, at))
    return tuple(spans)


async def _polled(engine: Any, rows: list[dict[str, Any]], *circles: str) -> Any:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOURCE_HEALTH), rows)
    return (await SqlPastDays(engine).readings(
        [EpisodeTarget("ann", ("ann",), circle, "family") for circle in circles],
        BEGIN, END, now_ms=END + 9 * GAP, poll_gap_ms=GAP)).polled


def _row(circle: str, at: int, kind: tuple[str, str, str, bool] = GOOD) -> dict[str, Any]:
    return {"scope": circle, "at_ms": at,
            **dict(zip(("source", "event", "outcome", "revoked"), kind, strict=True))}


async def test_the_unbroken_times_are_those_of_every_good_poll(engine: Any) -> None:
    rng = random.Random(20261226)
    kinds = (GOOD,) * 12 + (
        ("presence", "poll", "timeout", False), ("presence", "transition", "ok", False),
        ("presence", "poll", "ok", True), ("signal", "poll", "ok", False))
    rows: list[dict[str, Any]] = []
    good: dict[str, list[int]] = {"c1": [], "c2": []}
    for circle in good:
        at = BEGIN - 4 * GAP
        while at < END + 4 * GAP:
            kind = rng.choice(kinds)
            rows.append(_row(circle, at, kind))
            if kind == GOOD and BEGIN - GAP <= at <= END + GAP:
                good[circle].append(at)
            at += rng.choice((0, 7_000, 7_000, 60_000, GAP // 2, GAP - 1, GAP, GAP + 1, 3 * GAP))

    assert len(_unbroken(good["c1"])) > 5
    assert await _polled(engine, rows, *good, "never read") == {
        circle: _unbroken(moments) for circle, moments in good.items()}


async def test_a_poll_on_the_edge_counts_and_one_beyond_it_does_not(engine: Any) -> None:
    first, last = BEGIN - GAP, END + GAP
    found = await _polled(engine, [
        *(_row("begins", at) for at in (first - 1, first, first + GAP, first + GAP + 1)),
        *(_row("ends", at) for at in (last, last + 1)),
    ], "begins", "ends")
    assert found == {"begins": ((first, first + GAP + 1),), "ends": ((last, last),)}
