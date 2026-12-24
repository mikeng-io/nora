"""How somebody spent a time, over the stays, trips and times together the viewer may see."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest

from nora.infra.sql import create_sql_engine
from nora.location.domain.places import place_handle
from tests.web.past_days_world import DAY, HEADERS, ROAD, WINDOW, World, build_world, hour

FLAT = {"id": place_handle("c1", "p1"), "name": "Flat", "kind": "home"}


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        built = await build_world(engine)
        await built.record_audience()
        yield built
    finally:
        await engine.dispose()


async def _ask(aiohttp_client: Any, world: World, **params: str) -> tuple[str, Any]:
    client = await aiohttp_client(world.app())
    answer = await client.get("/v1/presence/statistics", headers=HEADERS,
                              params={**WINDOW, "person": "bob", **params})
    body = await answer.json()
    return body.get("outcome", answer.status), body.get("payload")


async def _a_day(world: World) -> int:
    """Bob sleeps at home till eight, is out from nine to one with Carol, and home from two."""
    home = await world.place("bob", kind="home", label="Flat", saved_in="c1", saved_id="p1")
    await world.stay("bob", hour(-2), hour(8), place=home)
    await world.trip("bob", hour(8), hour(9))
    await world.stay("bob", hour(9), hour(13), spot=ROAD)
    await world.stay("carol", hour(10), hour(13), spot=ROAD)
    await world.trip("bob", hour(13), hour(14))
    await world.stay("bob", hour(14), hour(23.5), place=home)
    return home


async def test_a_day_is_summed_over_what_was_seen(aiohttp_client: Any, world: World) -> None:
    await _a_day(world)
    outcome, payload = await _ask(aiohttp_client, world)
    assert outcome == "ok"
    (bob,) = payload["items"]
    assert bob["person"]["id"] == "bob"
    assert [(p["place"], p["seconds"]) for p in bob["places"]] == [(FLAT, 17.5 * 3600)]
    assert (bob["home_seconds"], bob["away_seconds"]) == (17.5 * 3600, 4 * 3600)
    assert (bob["trips"], bob["travel_seconds"]) == (2, 2 * 3600)
    assert bob["days"] == [{"date": "2026-12-18", "home_seconds": 17.5 * 3600,
                            "away_seconds": 4 * 3600, "travel_seconds": 2 * 3600}]
    assert (bob["longest"]["place"], bob["longest"]["since"][11:16]) == (FLAT, "14:00")
    assert [(c["person"]["id"], c["seconds"]) for c in bob["company"]] == [("carol", 3 * 3600)]


async def test_a_stay_kept_for_two_circles_counts_once(aiohttp_client: Any, world: World) -> None:
    world.circles["c2"] = world.circles["c1"]
    for person in ("alice", "bob", "carol"):
        await world.shares(person, circle="c2")
    await world.polled(DAY - timedelta(days=5), DAY + timedelta(days=3), circle="c2")
    people = ["alice", "bob", "carol"]
    await world.record_circles(DAY - timedelta(days=2), {"c1": people, "c2": people})
    await world.stay("bob", hour(3), hour(5), seen_by=("c1", "c2"))
    _, payload = await _ask(aiohttp_client, world)
    assert payload["items"][0]["away_seconds"] == 2 * 3600


async def test_what_is_not_known_is_absent_and_never_nought(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(3), hour(5))
    _, payload = await _ask(aiohttp_client, world)
    (bob,) = payload["items"]
    assert (bob["home_seconds"], bob["places"], bob["company"]) == (None, [], [])
    assert bob["days"][0]["home_seconds"] is None
    assert (await _ask(aiohttp_client, world, person="carol"))[1]["items"] == []


async def test_an_hour_is_usual_from_three_days_on(aiohttp_client: Any, world: World) -> None:
    home = await world.place("bob", kind="home", label="Flat", saved_in="c1", saved_id="p1")
    # Back at half past midnight once, which is still that evening.
    for day, back in ((-4, 23.5), (-3, 24.5), (-2, 24)):
        began, left = hour(24 * day + back), hour(24 * day + 32)
        await world.trip("bob", began - timedelta(hours=1), began)
        await world.stay("bob", began, left, place=home)
        await world.trip("bob", left, left + timedelta(hours=1))
    window = {"since": (DAY - timedelta(days=5)).isoformat()}
    _, payload = await _ask(aiohttp_client, world, **window)
    (place,) = payload["items"][0]["places"]
    assert (place["arrival"], place["departure"]) == ("00:00", "08:00")
    two = {"since": (DAY - timedelta(days=2, hours=2)).isoformat()}
    _, payload = await _ask(aiohttp_client, world, **two)
    (place,) = payload["items"][0]["places"]
    assert (place["arrival"], place["departure"]) == (None, None)


async def test_only_the_time_the_viewer_could_see_is_counted(
    aiohttp_client: Any, world: World,
) -> None:
    await _a_day(world)
    # Alice left the circle at eleven, and Carol before anything of the day.
    await world.record_circles(hour(-1), {"c1": ["alice", "bob"]})
    await world.record_circles(hour(11), {"c1": ["bob", "carol"]})
    outcome, payload = await _ask(aiohttp_client, world)
    assert outcome == "ok"
    (bob,) = payload["items"]
    assert (bob["home_seconds"], bob["away_seconds"]) == (8 * 3600, 2 * 3600)
    assert (bob["trips"], bob["company"]) == (1, [])
    world.circles["c1"] = frozenset({"bob", "carol"})
    assert (await _ask(aiohttp_client, world))[1]["items"] == []
