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


async def test_the_unbroken_times_are_those_of_every_good_poll(engine: Any) -> None:
    random.seed(20261226)
    kinds = (("presence", "poll", "ok", False),) * 12 + (
        ("presence", "poll", "timeout", False), ("presence", "transition", "ok", False),
        ("presence", "poll", "ok", True), ("signal", "poll", "ok", False))
    rows, good = [], {"c1": [], "c2": [], "never read": []}
    for circle in ("c1", "c2"):
        at = BEGIN - 4 * GAP
        while at < END + 4 * GAP:
            source, event, outcome, revoked = random.choice(kinds)
            rows.append({"source": source, "scope": circle, "event": event, "outcome": outcome,
                         "revoked": revoked, "at_ms": at})
            if (source, event, outcome, revoked) == kinds[0] and BEGIN - GAP <= at <= END + GAP:
                good[circle].append(at)
            at += random.choice((0, 7_000, 7_000, 60_000, GAP // 2, GAP - 1, GAP, GAP + 1, 3 * GAP))
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOURCE_HEALTH), rows)

    found = await SqlPastDays(engine).readings(
        [EpisodeTarget("ann", ("ann",), circle, "family") for circle in good],
        BEGIN, END, now_ms=END + 9 * GAP, poll_gap_ms=GAP)

    assert len(_unbroken(good["c1"])) > 5
    assert found.polled == {c: _unbroken(good[c]) for c in ("c1", "c2")}
