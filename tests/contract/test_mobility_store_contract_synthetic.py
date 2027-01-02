"""What the rollup reads of the Record, the same from Postgres and from the shared fake.

Fixes come back in one canonical order, `(recorded_ms, id)`, whatever times they describe, so
every schedule folds them alike. People, circles and coordinates are invented."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from nora.domain.rollup import EventPosition
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.mobility import SqlMobilityStore
from nora.testing.mobility import FakeMobilityStore
from tests.builders import HONG_KONG

T0 = 1_790_000_000_000
LAT, LNG = 22.3000, 114.1700
START = EventPosition(0, 0)


@pytest.fixture(params=["memory", "sql"])
async def store(_pg_engine_scope, request: Any) -> AsyncIterator[Any]:
    if request.param == "memory":
        yield FakeMobilityStore()
        return
    engine = create_sql_engine(request.getfixturevalue("clean_pg_url"))
    try:
        yield SqlMobilityStore(engine, tz_name=HONG_KONG.key)
    finally:
        await engine.dispose()


async def _fix(
    store: Any, *, id: int, ts: int, recorded: int, person: str = "p_alpha",
) -> None:
    await store._seed_fix_for_test(
        id=id, person_id=person, ts=ts, lat=LAT, lng=LNG, accuracy_m=50.0,
        wire_state="live", recorded_at=recorded,
    )


async def _read(store: Any, *, after: EventPosition = START, limit: int = 50) -> list[Any]:
    return await store.fixes_since(
        person_ids=["p_alpha"], after=after, through_ms=T0 + 100, limit=limit,
    )


async def test_fixes_come_in_the_order_they_were_recorded_page_after_page(store):
    # Described out of order, two recorded in one instant, one after the watermark.
    await _fix(store, id=1, ts=T0 + 9, recorded=T0 + 30)
    await _fix(store, id=2, ts=T0 + 5, recorded=T0 + 10)
    await _fix(store, id=4, ts=T0 + 7, recorded=T0 + 40)
    await _fix(store, id=3, ts=T0 + 8, recorded=T0 + 40)
    await _fix(store, id=5, ts=T0 + 6, recorded=T0 + 101)
    assert [e.fix.id for e in await _read(store)] == [2, 1, 3, 4]
    first = await _read(store, limit=3)
    assert [e.fix.id for e in first] == [2, 1, 3]
    assert [e.fix.id for e in await _read(store, after=first[-1].position)] == [4]


async def test_a_person_with_two_ids_has_one_history_page_after_page(store):
    async def page(after: EventPosition) -> list[Any]:
        return await store.fixes_since(
            person_ids=["p_former", "p_alpha"], after=after, through_ms=T0 + 100, limit=2,
        )

    for number, person in enumerate(("p_alpha", "p_former", "p_former", "p_alpha", "p_other"), 1):
        await _fix(store, id=number, ts=T0 + number, recorded=T0 + number, person=person)
    first = await page(START)
    second = await page(first[-1].position)
    assert [[e.fix.id for e in got] for got in (first, second)] == [[1, 2], [3, 4]]
    assert await page(second[-1].position) == []


async def test_the_latest_poll_is_the_newest_good_one_known_by_the_watermark(store):
    async def latest(*circles: str, through: int = T0 + 100) -> int | None:
        return await store.latest_poll_ms(circle_ids=circles, through_ms=through)

    assert await latest("c_one") is None
    await store._seed_poll_for_test(at_ms=T0 + 10, recorded_ms=T0 + 11, scope="c_one")
    await store._seed_poll_for_test(at_ms=T0 + 20, recorded_ms=T0 + 21, scope="c_two")
    await store._seed_poll_for_test(
        at_ms=T0 + 30, recorded_ms=T0 + 31, scope="c_one", outcome="error",
    )
    await store._seed_poll_for_test(at_ms=T0 + 40, recorded_ms=T0 + 101, scope="c_one")
    assert await latest("c_one") == T0 + 10
    assert await latest("c_one", "c_two") == T0 + 20
    assert await latest("c_one", through=T0 + 101) == T0 + 40
