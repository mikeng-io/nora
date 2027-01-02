"""When and where open intentions take place, as the social poller's rhythm and the nightly
checks read it."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.assess_dq import cross_room_duplicate_events
from nora.infra.sql.cognitive_graph_schema import INTENTION, REGISTRY
from nora.memory.wire import EventsToday
from tests.builders import HONG_KONG
from tests.infra.test_condition_matcher import _intention
from tests.infra.test_item_registration import _PERSON, _UNIT, engine  # noqa: F401

ZONE = HONG_KONG.key
#: 23:30 on 4 March where the unit lives, and still the afternoon of that day in UTC.
NOW = datetime(2026, 3, 4, 15, 30, tzinfo=UTC)
DEADLINE = NOW + timedelta(days=30)


async def _planned(engine: Any, key: str, event: dict[str, Any], **fields: Any) -> None:
    await _intention(engine, key, "untyped", {"text": "generated"}, **{
        "identities": [_PERSON], "deadline": DEADLINE, "event": event, **fields})


async def _today(engine: Any, *, person: str = _PERSON, units: tuple[str, ...] = (_UNIT,)) -> bool:
    return await EventsToday(engine, HONG_KONG)(person, units, NOW)


@pytest.mark.parametrize(("event", "today"), [
    ({"since": "2026-03-04T20:00:00+08:00"}, True),
    ({"since": "2026-03-05T00:00:00+08:00"}, False),
    ({"since": "2026-03-03T23:59:00+08:00"}, False),
    ({"since": "2026-03-02T09:00:00+08:00", "until": "2026-03-06T18:00:00+08:00"}, True),
    ({"date": "2026-03-04", "zone": ZONE}, True),
    ({"date": "2026-03-05", "zone": ZONE}, False),
    ({"places": [{"name": "Harbour Lane"}]}, False),
])
async def test_a_plan_counts_on_the_local_day_it_takes_place(engine, event, today):
    await _planned(engine, "intention:one", event)
    assert await _today(engine) is today


async def test_only_an_open_plan_about_the_person_in_their_unit_counts(engine):
    event = {"date": "2026-03-04", "zone": ZONE}
    await _planned(engine, "intention:one", event)
    assert await _today(engine)
    assert not await _today(engine, person="somebody-else")
    assert not await _today(engine, units=("another-unit",))
    assert not await _today(engine, units=())

    async with engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).values(
            state="ended", ending="dropped", ended_at=NOW))
    assert not await _today(engine)


async def test_a_forgotten_plan_does_not_count(engine):
    await _planned(engine, "intention:one", {"date": "2026-03-04", "zone": ZONE})
    async with engine.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(REGISTRY.c.id == "intention:one").values(
            state="tombstoned", tombstoned_at=NOW, content_hash="generated"))
    assert not await _today(engine)


async def test_a_plan_that_cannot_be_read_hides_no_other(engine):
    await _planned(engine, "intention:bad", {"date": "2026-03-04", "zone": "No/Where"})
    assert not await _today(engine)
    await _planned(engine, "intention:good", {"date": "2026-03-04", "zone": ZONE})
    assert await _today(engine)


HARBOUR = [{"name": "Harbour Lane", "circle": "circle-1", "place": "p1"}]
DINNER = {"since": "2026-03-04T19:00:00+08:00", "places": HARBOUR}


@pytest.mark.parametrize(("other", "room", "status"), [
    (DINNER, "signal:second-room", "fail"),
    ({"date": "2026-03-04", "zone": ZONE, "places": HARBOUR}, "signal:second-room", "fail"),
    (DINNER, "signal:first-room", "ok"),
    (DINNER, None, "ok"),
    ({**DINNER, "since": "2026-03-04T21:00:00+08:00"}, "signal:second-room", "ok"),
    ({**DINNER, "places": [{"name": "Harbour Lane"}]}, "signal:second-room", "ok"),
])
async def test_one_happening_held_from_two_rooms_is_listed(engine, other, room, status):
    await _planned(engine, "intention:one", DINNER, origin_room="signal:first-room")
    await _planned(engine, "intention:two", other, origin_room=room)
    async with engine.connect() as conn:
        found = await cross_room_duplicate_events(conn)
    assert found.status == status
    assert found.sample == (("intention:one/intention:two",) if status == "fail" else ())
