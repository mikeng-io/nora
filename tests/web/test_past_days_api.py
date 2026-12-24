"""`presence` `stays`, `trips` and `times-together` on the public door, over the real stores:
who sees which part of a past day, and that a day that cannot be read is never an empty one."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.presence import WireState
from nora.infra.sql import create_sql_engine
from nora.location.domain.places import place_handle
from nora.memory.wire import SqlPastDays
from tests.web.past_days_world import (
    BEGAN,
    DAY,
    HEADERS,
    NOW,
    ROAD,
    ROOM,
    ROOM_SCOPE,
    SPOT,
    WINDOW,
    World,
    build_world,
    hour,
    ms,
)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def world(engine: Any) -> World:
    made = await build_world(engine)
    await made.record_audience()
    return made


async def _get(client: Any, path: str, **params: str) -> tuple[int, dict[str, Any]]:
    response = await client.get(f"/v1/presence/{path}", params=params, headers=HEADERS)
    return response.status, await response.json()


async def _ask(aiohttp_client: Any, world: World, path: str = "stays",
               **params: str) -> tuple[str, dict[str, Any] | None]:
    client = await aiohttp_client(world.app())
    _, body = await _get(client, path, **{**WINDOW, **params})
    return body["outcome"], body["payload"]


def _spans(payload: dict[str, Any] | None) -> list[tuple[str, datetime, datetime]]:
    assert payload is not None
    return [(i["person"]["id"], datetime.fromisoformat(i["since"]),
             datetime.fromisoformat(i["until"])) for i in payload["items"]]


async def test_a_past_day_names_who_stayed_where_and_how_they_moved(
    aiohttp_client: Any, world: World,
) -> None:
    home = await world.place("bob", kind="home", label="Bob's", saved_in="c1", saved_id="p1")
    street = await world.place("bob", label="A Street")
    await world.stay("bob", hour(-3), hour(9), place=home)
    trip = await world.trip("bob", hour(9.5), hour(10))
    # What only another circle received on the way is no part of the line.
    await world.fixes("bob", hour(9.75), hour(9.75), circle="c2")
    await world.stay("bob", hour(10.5), hour(12), place=street)
    client = await aiohttp_client(world.app())

    status, body = await _get(client, "stays", **WINDOW)
    assert (status, body["outcome"], body["payload"]["complete"]) == (200, "ok", True)
    late, early = body["payload"]["items"]
    assert late["place"] == {"id": None, "name": "A Street", "kind": None}
    assert early["place"] == {
        "id": place_handle("c1", "p1"), "name": "Bob's", "kind": "home"}
    assert early["person"] == {"id": "bob", "name": "Bob"}
    assert early["point"] == {"latitude": SPOT[0], "longitude": SPOT[1], "accuracy_m": 50.0}
    # Cut to the window, in the installation's own offset.
    assert (early["since"], early["until"]) == (
        "2026-12-18T00:00:00+08:00", "2026-12-18T09:00:00+08:00")

    _, body = await _get(client, "trips", **WINDOW)
    (listed,) = body["payload"]["items"]
    assert (listed["from_place"]["name"], listed["to_place"]["name"], listed["kind"]) == (
        "Bob's", "A Street", "unknown")
    assert listed["line"] is None
    _, body = await _get(client, f"trips/{trip}")
    assert body["payload"]["id"] == trip
    line = [(at["latitude"], at["longitude"]) for at in body["payload"]["line"]]
    assert line == [ROAD, ROAD]
    assert [at["taken_at"] for at in body["payload"]["line"]] == [
        "2026-12-18T09:30:00+08:00", "2026-12-18T10:00:00+08:00"]
    # One day by its date is drawn at once, every trip with its line.
    _, by_day = await _get(client, "trips", date="2026-12-18")
    assert by_day["payload"]["items"] == [body["payload"]]


async def test_without_a_window_it_is_today_in_the_installations_timezone(
    aiohttp_client: Any, world: World,
) -> None:
    today = datetime.fromisoformat("2026-12-20T00:00:00+08:00")
    await world.stay("bob", today - timedelta(hours=2), today + timedelta(hours=3))
    client = await aiohttp_client(world.app())
    _, body = await _get(client, "stays")
    assert _spans(body["payload"]) == [("bob", today, today + timedelta(hours=3))]


async def test_a_circle_left_since_hides_the_day(aiohttp_client: Any, world: World) -> None:
    await world.stay("bob", hour(2), hour(4))
    assert _spans((await _ask(aiohttp_client, world))[1])
    world.circles["c1"] = frozenset({"alice", "carol"})
    outcome, payload = await _ask(aiohttp_client, world)
    assert (outcome, payload and payload["items"]) == ("ok", [])


async def test_a_day_ends_where_the_circle_of_that_time_ended(
    aiohttp_client: Any, world: World,
) -> None:
    """Shared again now, but not from three to six then: that part is not shown."""
    await world.record_circles(hour(3), {"c1": ["alice", "carol"]})
    await world.record_circles(hour(6), {"c1": ["alice", "bob", "carol"]})
    await world.stay("bob", hour(2), hour(8))
    _, payload = await _ask(aiohttp_client, world)
    assert _spans(payload) == [("bob", hour(6), hour(8)), ("bob", hour(2), hour(3))]
    assert payload is not None and payload["complete"] is True


async def test_somebody_who_stopped_sharing_is_on_no_day(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(2), hour(4))
    trip = await world.trip("bob", hour(4.5), hour(5))
    await world.shares("bob", WireState.SHARING_OFF, at=NOW)
    assert (await _ask(aiohttp_client, world))[1]["items"] == []
    assert (await _ask(aiohttp_client, world, person="bob"))[0] == "ok"
    assert (await _ask(aiohttp_client, world, "trips"))[1]["items"] == []
    client = await aiohttp_client(world.app())
    assert (await _get(client, f"trips/{trip}"))[1]["outcome"] == "nothing_found"


async def test_somebody_of_whom_sharing_cannot_be_told_is_unread_not_absent(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(2), hour(4))
    await world.stay("carol", hour(2), hour(4))
    await world.shares("bob", WireState.UNAVAILABLE, at=NOW)
    assert (await _ask(aiohttp_client, world, person="bob"))[0] == "unavailable"
    _, payload = await _ask(aiohttp_client, world)
    assert [who for who, *_ in _spans(payload)] == ["carol"]
    assert payload is not None and payload["complete"] is False


@pytest.mark.parametrize("lost", ["membership", "location", "view"])
async def test_a_room_lost_now_hides_the_day(
    aiohttp_client: Any, world: World, lost: str,
) -> None:
    await world.stay("bob", hour(2), hour(4))
    if lost == "membership":
        await world.bindings.set_membership(
            person_id="bob", scope=ROOM_SCOPE, member=False, source="authored")
    elif lost == "location":
        world.loc_units.pop(ROOM)
    else:
        standing = await world.statements.all_statements()
        await world.statements.change(release=standing, operation_id="op-lost")
        await world.authority.publish()
    outcome, payload = await _ask(aiohttp_client, world)
    assert (outcome, payload and payload["items"]) == ("ok", [])


@pytest.mark.parametrize("then", ["location_off", "bob_not_in_room", "alice_not_in_room"])
async def test_a_room_that_did_not_admit_them_then_hides_the_day(
    aiohttp_client: Any, world: World, then: str,
) -> None:
    if then == "location_off":
        await world.record_policy(BEGAN + timedelta(hours=1), location=False)
        await world.record_policy(hour(30))
    else:
        there = ("alice", "carol") if then == "bob_not_in_room" else ("bob", "carol")
        await world.record_roster(BEGAN + timedelta(hours=1), *there)
        await world.record_roster(hour(30), "alice", "bob", "carol")
    await world.stay("bob", hour(2), hour(4))
    trip = await world.trip("bob", hour(5), hour(5.5))
    outcome, payload = await _ask(aiohttp_client, world, person="bob")
    assert (outcome, payload and payload["items"]) == ("ok", [])
    client = await aiohttp_client(world.app())
    assert (await _get(client, f"trips/{trip}"))[1]["outcome"] == "nothing_found"


async def test_a_day_before_the_audience_was_recorded_is_unavailable(
    aiohttp_client: Any, engine: Any,
) -> None:
    world = await build_world(engine)
    await world.record_audience(hour(24))
    await world.stay("bob", hour(2), hour(4))
    trip = await world.trip("bob", hour(5), hour(5.5))
    for path in ("stays", "trips", "times-together"):
        assert await _ask(aiohttp_client, world, path) == ("unavailable", None)
    client = await aiohttp_client(world.app())
    status, body = await _get(client, f"trips/{trip}")
    assert (status, body["outcome"]) == (503, "unavailable")


async def test_an_unreadable_part_is_left_out_and_said(
    aiohttp_client: Any, world: World,
) -> None:
    await world.record_roster(hour(3), available=False)
    await world.record_roster(hour(5), "alice", "bob", "carol")
    await world.stay("bob", hour(2), hour(8))
    _, payload = await _ask(aiohttp_client, world)
    # The roster of two hours is missing, and nothing says that anybody left: one stay.
    assert _spans(payload) == [("bob", hour(2), hour(8))]
    assert payload is not None and payload["complete"] is False
    await world.record_circles(hour(6), None)
    assert (await _ask(aiohttp_client, world, since=hour(6).isoformat()))[0] == "unavailable"


async def test_an_invisible_person_an_unknown_one_and_an_empty_day_answer_the_same(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(2), hour(4))
    world.circles["c1"] = frozenset({"alice", "carol"})
    answers = [await _ask(aiohttp_client, world, person=who) for who in ("bob", "nobody", "carol")]
    assert answers[0] == answers[1] == answers[2]
    client = await aiohttp_client(world.app())
    trip = await world.trip("bob", hour(5), hour(5.5))
    hidden, absent = [
        (await _get(client, f"trips/{key}"))[1] for key in (trip, "trip:never")]
    for body in (hidden, absent):
        body.pop("trace")
    assert hidden == absent


async def test_time_together_never_says_that_a_hidden_person_was_there(
    aiohttp_client: Any, world: World,
) -> None:
    for who, start, end in (("alice", 2, 4), ("bob", 3, 7), ("carol", 6, 8)):
        await world.stay(who, hour(start), hour(end))
    _, payload = await _ask(aiohttp_client, world, "times-together")
    assert payload is not None
    assert [[p["id"] for p in i["people"]] for i in payload["items"]] == [
        ["bob", "carol"], ["alice", "bob"]]
    assert [(i["since"][11:16], i["until"][11:16]) for i in payload["items"]] == [
        ("06:00", "07:00"), ("03:00", "04:00")]
    # Without Bob nothing says that he was there, or that anybody was with him.
    await world.shares("bob", WireState.SHARING_OFF, at=NOW)
    outcome, payload = await _ask(aiohttp_client, world, "times-together")
    assert (outcome, payload) == (
        "ok", {"items": [], "order": "since desc,id", "next_cursor": None, "complete": True})


async def test_time_together_names_only_who_is_there_the_whole_time(
    aiohttp_client: Any, world: World,
) -> None:
    for who, start, end in (("alice", 1, 20), ("bob", 2, 3), ("carol", 18, 19)):
        await world.stay(who, hour(start), hour(end))
    _, payload = await _ask(aiohttp_client, world, "times-together")
    assert payload is not None
    assert [([p["id"] for p in i["people"]], i["since"][11:16], i["until"][11:16])
            for i in payload["items"]] == [
        (["alice", "carol"], "18:00", "19:00"), (["alice", "bob"], "02:00", "03:00")]


async def test_time_together_ends_for_somebody_where_the_audience_did(
    aiohttp_client: Any, world: World,
) -> None:
    await world.record_circles(hour(3), {"c1": ["alice", "bob"]})
    await world.record_circles(hour(30), {"c1": ["alice", "bob", "carol"]})
    for who in ("alice", "bob", "carol"):
        await world.stay(who, hour(1), hour(12))
    _, payload = await _ask(aiohttp_client, world, "times-together")
    assert payload is not None
    assert [([p["id"] for p in i["people"]], i["since"][11:16], i["until"][11:16])
            for i in payload["items"]] == [
        (["alice", "bob"], "03:00", "12:00"), (["alice", "bob", "carol"], "01:00", "03:00")]


async def test_time_together_names_only_those_who_may_be_seen(
    aiohttp_client: Any, world: World,
) -> None:
    for who in ("alice", "bob", "carol"):
        await world.stay(who, hour(2), hour(4))
    world.circles["c1"] = frozenset({"alice", "carol"})
    _, payload = await _ask(aiohttp_client, world, "times-together")
    assert payload is not None
    (met,) = payload["items"]
    assert [p["id"] for p in met["people"]] == ["alice", "carol"]
    assert "bob" not in str(payload).lower()


async def test_a_place_only_another_circle_saved_is_not_named(
    aiohttp_client: Any, world: World,
) -> None:
    theirs = await world.place("bob", kind="home", label="Grandma's", saved_in="c2", saved_id="p2")
    await world.stay("bob", hour(2), hour(4), place=theirs)
    _, payload = await _ask(aiohttp_client, world)
    assert payload is not None
    (stay,) = payload["items"]
    assert stay["place"] is None
    assert "Grandma" not in str(payload)


@pytest.mark.parametrize("elsewhere", [False, True])
async def test_a_quiet_phone_parts_nothing_unless_another_circle_heard_it(
    aiohttp_client: Any, world: World, elsewhere: bool,
) -> None:
    """A resting phone may say nothing for longer than half an hour."""
    await world.stay("bob", hour(0), hour(8), seen_by=())
    for start, end in ((hour(0), hour(3)), (hour(3.55), hour(8))):
        await world.fixes("bob", start, end)
    trip = await world.trip("bob", hour(9), hour(10), seen_by=())
    for at in (hour(9), hour(9.1), hour(9.7), hour(10)):
        await world.fixes("bob", at, at, spot=ROAD)
    if elsewhere:
        for at in (hour(3.2), hour(9.4)):
            await world.fixes("bob", at, at, circle="c2")
    _, stays = await _ask(aiohttp_client, world)
    _, trips = await _ask(aiohttp_client, world, "trips")
    assert trips is not None
    if elsewhere:
        assert _spans(stays) == [("bob", hour(3.55), hour(8)), ("bob", hour(0), hour(3))]
        assert trips["items"] == []
    else:
        assert _spans(stays) == [("bob", hour(0), hour(8))]
        assert [i["id"] for i in trips["items"]] == [trip]


async def _unseen(aiohttp_client: Any, world: World) -> list[tuple[str, datetime | None]]:
    """Every leg of Bob's day, oldest first, with since when he had not been seen before it."""
    legs = []
    for path in ("stays", "trips"):
        _, payload = await _ask(aiohttp_client, world, path, person="bob")
        assert payload is not None
        legs += [(i["since"], path, i["previously_seen_at"]) for i in payload["items"]]
    return [(path, since and datetime.fromisoformat(since)) for _, path, since in sorted(legs)]


async def _day_with_a_gap(world: World, *circles: str) -> str:
    """At home until four, nothing for 45 minutes, on the way until five, and there at once."""
    await world.stay("bob", hour(2), hour(4), seen_by=circles)
    trip = await world.trip("bob", hour(4.75), hour(5), seen_by=circles)
    await world.stay("bob", hour(5.1), hour(6), seen_by=circles)
    return trip


async def test_a_leg_after_a_long_gap_says_since_when_nobody_was_seen(
    aiohttp_client: Any, world: World,
) -> None:
    trip = await _day_with_a_gap(world, "c1")
    await world.stay("bob", hour(6.8), hour(7))
    assert await _unseen(aiohttp_client, world) == [
        ("stays", None), ("trips", hour(4)), ("stays", None), ("stays", hour(6))]
    client = await aiohttp_client(world.app())
    _, body = await _get(client, f"trips/{trip}")
    assert body["payload"]["previously_seen_at"] == "2026-12-18T04:00:00+08:00"


@pytest.mark.parametrize("why", [
    "paused", "paused_briefly", "left_the_circle", "location_off", "not_in_the_room",
    "heard_elsewhere", "one_stray_position"])
async def test_a_gap_is_told_alike_whatever_its_reason(
    aiohttp_client: Any, world: World, why: str,
) -> None:
    """The whole answers are compared with those of a day on which only the phone was quiet."""
    async def answers() -> list[Any]:
        return [await _ask(aiohttp_client, world, path, **asked)
                for path in ("stays", "trips") for asked in ({}, {"person": "bob"})]

    await _day_with_a_gap(world, "c1")
    quiet = await answers()
    assert all(payload and payload["complete"] for _, payload in quiet)
    assert await _unseen(aiohttp_client, world) == [
        ("stays", None), ("trips", hour(4)), ("stays", None)]
    start, end = hour(4) + timedelta(seconds=1), hour(4.75) - timedelta(seconds=1)
    if why in ("paused", "paused_briefly"):
        if why == "paused_briefly":
            start, end = hour(4.3), hour(4.3) + timedelta(minutes=5)
        await world.shares("bob", WireState.SHARING_OFF, at=start)
        await world.shares("bob", WireState.LIVE, at=end)
    elif why == "left_the_circle":
        await world.record_circles(start, {"c1": ["alice", "carol"]})
        await world.record_circles(end, {"c1": ["alice", "bob", "carol"]})
    elif why == "location_off":
        await world.record_policy(start, location=False)
        await world.record_policy(end)
    elif why == "not_in_the_room":
        await world.record_roster(start, "alice", "carol")
        await world.record_roster(end, "alice", "bob", "carol")
    else:
        await world.fixes("bob", hour(4.3), hour(4.3), spot=ROAD,
                          circle="c2" if why == "heard_elsewhere" else "c1")
    assert await answers() == quiet


@pytest.mark.parametrize("why", ["not_polled", "not_known"])
async def test_a_gap_that_was_not_read_is_told_alike_in_an_incomplete_list(
    aiohttp_client: Any, world: World, why: str,
) -> None:
    await _day_with_a_gap(world, "c1")
    if why == "not_polled":
        await world.not_polled(hour(4.1), hour(4.6))
    else:
        await world.shares("bob", WireState.UNAVAILABLE, at=hour(4.1))
        await world.shares("bob", WireState.LIVE, at=hour(4.6))
    assert await _unseen(aiohttp_client, world) == [
        ("stays", None), ("trips", hour(4)), ("stays", None)]
    _, payload = await _ask(aiohttp_client, world)
    assert payload is not None and payload["complete"] is False


@pytest.mark.parametrize("cut", [False, True])
async def test_a_gap_across_midnight_is_told_with_the_leg_that_ends_it(
    aiohttp_client: Any, world: World, cut: bool,
) -> None:
    """A stay that had begun before the window is told from midnight on, so nothing led to it."""
    await world.stay("bob", hour(-3), hour(-2))
    await world.stay("bob", hour(-1 if cut else 0.5), hour(1.5))
    assert await _unseen(aiohttp_client, world) == [("stays", None if cut else hour(-2))]


async def test_positions_that_are_all_far_apart_are_not_an_empty_day(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(1), hour(8), seen_by=())
    for n in range(13):
        at = hour(1) + timedelta(minutes=35 * n)
        await world.fixes("bob", at, at)
    _, payload = await _ask(aiohttp_client, world)
    assert _spans(payload) == [("bob", hour(1), hour(8))]


async def test_a_pause_of_sharing_is_no_part_of_a_day(aiohttp_client: Any, world: World) -> None:
    """Bob paused from three to nine: what was computed across it is not told there."""
    await world.shares("bob", WireState.SHARING_OFF, at=hour(3))
    await world.shares("bob", WireState.LIVE, at=hour(9))
    await world.stay("bob", hour(2), hour(10))
    crossing = await world.trip("bob", hour(8.5), hour(9.5))
    after = await world.trip("bob", hour(10.5), hour(11))
    _, payload = await _ask(aiohttp_client, world)
    assert _spans(payload) == [("bob", hour(9), hour(10)), ("bob", hour(2), hour(3))]
    # He paused: that is known, and nothing is missing.
    assert payload is not None and payload["complete"] is True
    _, payload = await _ask(aiohttp_client, world, "trips")
    assert payload is not None and [i["id"] for i in payload["items"]] == [after]
    client = await aiohttp_client(world.app())
    assert (await _get(client, f"trips/{crossing}"))[1]["outcome"] == "nothing_found"


@pytest.mark.parametrize(("why", "until", "whole"), [
    ("not_polled", 5.5, True), ("no_audience", 5.5, True), ("moved_house", 6.9, True),
    ("not_polled", 7.5, False), ("not_known", 5.5, False), ("paused_too", 5.5, False),
    ("refused_too", 5.5, False)])
async def test_only_a_gap_of_our_own_records_leaves_a_stay_whole(
    aiohttp_client: Any, world: World, why: str, until: float, whole: bool,
) -> None:
    """Bob is at one place before and after: a gap of ours is said and parts nothing, and one in
    which he may not have shared, or that is too long, parts his stay."""
    if why in ("not_polled", "moved_house", "paused_too"):
        await world.not_polled(hour(5), hour(until))
    if why in ("no_audience", "moved_house", "refused_too"):
        await world.record_circles(hour(5), None)
        await world.record_circles(hour(until), {"c1": ["alice", "bob", "carol"]})
    if why == "refused_too":
        await world.record_policy(hour(5.1), location=False)
        await world.record_policy(hour(5.2))
    if why in ("not_known", "paused_too"):
        state = WireState.UNAVAILABLE if why == "not_known" else WireState.SHARING_OFF
        await world.shares("bob", state, at=hour(5))
        await world.shares("bob", WireState.LIVE, at=hour(until))
    await world.stay("bob", hour(2), hour(8))
    _, payload = await _ask(aiohttp_client, world)
    assert _spans(payload) == ([("bob", hour(2), hour(8))] if whole else [
        ("bob", hour(until), hour(8)), ("bob", hour(2), hour(5))])
    assert payload is not None and payload["complete"] is False


async def test_a_trip_hidden_by_an_unread_time_past_the_window_is_said(
    aiohttp_client: Any, world: World,
) -> None:
    await world.not_polled(hour(24.1), hour(24.6))
    await world.trip("bob", hour(23.8), hour(24.8))
    outcome, payload = await _ask(aiohttp_client, world, "trips")
    assert payload is not None
    assert (outcome, payload["items"], payload["complete"]) == ("ok", [], False)


async def test_one_circle_that_cannot_be_read_now_leaves_the_day_incomplete(
    aiohttp_client: Any, world: World,
) -> None:
    await world.stay("bob", hour(2), hour(4))
    world.circles["c2"] = frozenset({"alice", "bob"})
    await world.shares("bob", WireState.UNAVAILABLE, circle="c2")
    _, payload = await _ask(aiohttp_client, world, person="bob")
    assert _spans(payload) == [("bob", hour(2), hour(4))]
    assert payload is not None and payload["complete"] is False


async def test_a_viewer_who_joined_the_circle_later_sees_nothing_before(
    aiohttp_client: Any, world: World,
) -> None:
    await world.record_circles(hour(-100), {"c1": ["bob", "carol"]})
    await world.record_circles(hour(6), {"c1": ["alice", "bob", "carol"]})
    await world.stay("bob", hour(2), hour(8))
    assert _spans((await _ask(aiohttp_client, world))[1]) == [("bob", hour(6), hour(8))]


@pytest.mark.parametrize("seen", ["middle", "beginning", "end"])
async def test_a_trip_is_shown_to_a_circle_that_saw_both_its_ends(
    aiohttp_client: Any, world: World, seen: str,
) -> None:
    await world.trip("bob", hour(9), hour(9.4), seen_by=("c2",))
    await world.fixes("bob", hour(8.9), hour(8.9))
    await world.fixes("bob", hour(9.5), hour(9.5))
    spots = {"middle": (9.2,), "beginning": (9, 9.2), "end": (9.2, 9.4)}[seen]
    for at in spots:
        await world.fixes("bob", hour(at), hour(at))
    assert (await _ask(aiohttp_client, world, "trips"))[1]["items"] == []


async def test_what_only_another_circle_saw_is_not_shown(
    aiohttp_client: Any, world: World,
) -> None:
    """Bob shares two circles; the one Alice is in saw him until five only."""
    await world.stay("bob", hour(2), hour(8), seen_by=("c2",))
    await world.fixes("bob", hour(2), hour(5))
    await world.trip("bob", hour(9), hour(10), seen_by=("c2",))
    assert _spans((await _ask(aiohttp_client, world))[1]) == [("bob", hour(2), hour(5))]
    assert (await _ask(aiohttp_client, world, "trips"))[1]["items"] == []
    # Nor what lies between two times that its own circle saw.
    await world.fixes("bob", hour(7), hour(8))
    assert _spans((await _ask(aiohttp_client, world))[1]) == [
        ("bob", hour(7), hour(8)), ("bob", hour(2), hour(5))]


@pytest.mark.parametrize("fault", [
    "behind", "never_computed", "not_polled", "gap", "held", "too_old", "never_said"])
async def test_an_unread_day_is_never_told_as_an_empty_one(
    aiohttp_client: Any, engine: Any, fault: str,
) -> None:
    """Unavailable where nothing of it could be told, and otherwise said to be incomplete."""
    clock = (lambda: NOW + timedelta(days=40)) if fault == "too_old" else (lambda: NOW)
    world = await build_world(engine, clock=clock)
    await world.record_audience()
    assert (await _ask(aiohttp_client, world, person="bob"))[0] == (
        "unavailable" if fault == "too_old" else "ok")  # the control: read, and empty
    changes = {
        "behind": "UPDATE rollup_fold_state SET logical_now_ms = 1 WHERE subject_id = 'bob'",
        "never_computed": "DELETE FROM rollup_fold_state WHERE subject_id = 'bob'",
        "not_polled": "UPDATE source_health SET outcome = 'error'",
    }
    if fault == "gap":  # between good readings
        await world.not_polled(hour(5), hour(5.5))
    if fault == "never_said":  # when they shared, before the first word of it
        changes[fault] = "UPDATE presence_member_state SET at_ms = at_ms + :later"
    if fault == "held":
        await world.stay("bob", hour(2), hour(4))
        changes[fault] = (
            "INSERT INTO graph_aggregate_revocation"
            " (unit, family, native_key, build_id, revoked_at, restored)"
            " SELECT unit, 'presence_stays', id::text, build_id, now(), false FROM presence_stays")
    if fault in changes:
        async with engine.begin() as conn:
            await conn.execute(sa.text(changes[fault]), {"later": ms(hour(12)) - ms(BEGAN)})
    outcome, payload = await _ask(aiohttp_client, world, person="bob")
    if fault in ("too_old", "not_polled"):
        assert (outcome, payload) == ("unavailable", None)
    else:
        assert payload is not None
        assert (outcome, payload["items"], payload["complete"]) == ("ok", [], False)


@pytest.mark.parametrize("path", ["stays", "trips", "times-together", "statistics"])
async def test_one_phone_without_signal_leaves_the_others_day_readable(
    aiohttp_client: Any, world: World, path: str,
) -> None:
    """Carol has not been heard of since: nobody else moved, and that is an answer."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE rollup_fold_state SET logical_now_ms = :at WHERE subject_id = 'carol'"),
            {"at": ms(hour(17))})
    client = await aiohttp_client(world.app())
    status, body = await _get(client, path, **WINDOW)
    assert (status, body["outcome"], body["payload"]["items"], body["payload"]["complete"]) == (
        200, "ok", [], False)
    assert body["from"]["failed"] == [f"presence.{path}"]


async def test_a_failed_read_is_unavailable_and_logs_nobody(
    aiohttp_client: Any, engine: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    class _Broken(SqlPastDays):
        async def episodes(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError(f"bob at {SPOT}")

    world = await build_world(engine, episodes=_Broken(engine))
    await world.record_audience()
    assert await _ask(aiohttp_client, world) == ("unavailable", None)
    assert "bob" not in caplog.text and str(SPOT) not in caplog.text


@pytest.mark.parametrize("change", ["circle", "sharing"])
async def test_access_lost_while_reading_releases_nothing(
    aiohttp_client: Any, engine: Any, change: str,
) -> None:
    class _Leaving(SqlPastDays):
        async def episodes(self, *args: Any, **kwargs: Any) -> Any:
            found = await super().episodes(*args, **kwargs)
            if change == "circle":
                world.circles["c1"] = frozenset({"alice", "carol"})
            else:
                await world.shares("bob", WireState.SHARING_OFF, at=NOW)
            return found

    world = await build_world(engine, episodes=_Leaving(engine))
    await world.record_audience()
    await world.stay("bob", hour(2), hour(4))
    assert await _ask(aiohttp_client, world) == ("unavailable", None)


async def test_a_stay_still_going_on_is_shown_until_its_last_position(
    aiohttp_client: Any, world: World,
) -> None:
    await world.place("bob", kind="home", label="Bob's", saved_in="c1", saved_id="p1")
    await world.fixes("bob", hour(20), NOW - timedelta(minutes=10))
    await world.staying("bob", hour(20), NOW - timedelta(minutes=10))
    _, payload = await _ask(aiohttp_client, world)
    assert _spans(payload) == [("bob", hour(20), hour(24))]
    assert payload is not None and payload["items"][0]["place"]["name"] == "Bob's"


async def test_one_day_takes_as_many_statements_for_forty_stays_as_for_one(
    aiohttp_client: Any, world: World, engine: Any,
) -> None:
    seen: list[str] = []

    @sa.event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    client = await aiohttp_client(world.app())

    async def ask(path: str) -> tuple[int, int, int]:
        seen.clear()
        _, body = await _get(client, path, date="2026-12-18", person="bob", limit="200")
        episodes = [s for s in seen if "presence_stays" in s or "rollup_fold_state" in s]
        return len(body["payload"]["items"]), len(episodes), len(seen)

    async def half_hour(n: int) -> None:
        await world.stay("bob", hour(n / 2), hour(n / 2 + 0.2))
        await world.trip("bob", hour(n / 2 + 0.3), hour(n / 2 + 0.4))

    await half_hour(0)
    await ask("stays")  # reads what the recorded audience says, once
    one = [await ask(path) for path in ("stays", "trips")]
    for n in range(1, 40):
        await half_hour(n)
    many = [await ask(path) for path in ("stays", "trips")]
    assert [(a[0], b[0]) for a, b in zip(one, many, strict=True)] == [(1, 40), (1, 40)]
    assert [a[1:] for a in one] == [b[1:] for b in many]
    assert {b[1] for b in many} == {2}


async def test_pages_follow_one_another_and_a_cursor_keeps_its_question(
    aiohttp_client: Any, world: World,
) -> None:
    for n in range(5):
        await world.stay("bob", hour(n), hour(n + 0.5))
    client = await aiohttp_client(world.app())
    found, cursor = [], None
    for _ in range(3):
        extra = {} if cursor is None else {"cursor": cursor}
        _, body = await _get(client, "stays", limit="2", **WINDOW, **extra)
        assert body["payload"]["complete"] is True
        found += _spans(body["payload"])
        cursor = body["payload"]["next_cursor"] or cursor
    assert [start for _, start, _ in found] == [hour(n) for n in (4, 3, 2, 1, 0)]
    assert body["payload"]["next_cursor"] is None
    assert (await _get(client, "stays", cursor=cursor, person="bob", **WINDOW))[0] == 400
    assert (await _get(client, "trips", cursor=cursor, **WINDOW))[0] == 400


async def test_a_window_is_refused_when_it_is_too_long_or_ends_before_it_starts(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.app())
    for since, until in ((DAY, DAY), (DAY - timedelta(days=31, seconds=1), DAY)):
        assert (await _get(client, "stays", since=since.isoformat(),
                           until=until.isoformat()))[0] == 400
    for past in ("0001-01-01", "1969-12-31", "9999-12-31"):
        assert (await _get(client, "stays", date=past))[0] == 400
    for since, until in (("0001-01-01T00:00:00+14:00", "0001-01-02T00:00:00+14:00"),
                         ("9999-12-30T00:00:00-12:00", "9999-12-31T23:59:59-12:00")):
        assert (await _get(client, "stays", since=since, until=until))[0] == 400
    for asked in ({"since": "yesterday"}, {"since": DAY.isoformat()},
                  {**WINDOW, "date": "2026-12-18"}, {"date": "18 December"}):
        assert (await _get(client, "stays", **asked))[0] == 400


async def test_only_the_map_read_can_carry_a_coordinate(
    aiohttp_client: Any, world: World,
) -> None:
    client = await aiohttp_client(world.app())
    document = await (await client.get("/v1/contract", headers=HEADERS)).json()
    schemas = document["components"]["schemas"]

    def reaching(name: str) -> set[str]:
        """Every type that holds `name`, however deep."""
        found, grown = {name}, True
        while grown:
            more = {key for key, schema in schemas.items() if key not in found and any(
                f'schemas/{one}"' in json.dumps(schema) for one in found)}
            found, grown = found | more, bool(more)
        return found

    # A point of a trip's line is a coordinate with its time.
    held = {name for name, schema in schemas.items() if "latitude" in schema.get("properties", {})}
    # What was guessed is told in types of its own, so that no position is one of them.
    assert held == {"Coordinate", "TripPoint", "GuessedPoint", "GuessedStop"}
    answers = {f'schemas/{name}"' for one in held for name in reaching(one)}
    assert {path for path, methods in document["paths"].items()
            if any(name in json.dumps(methods) for name in answers)} == {
        "/v1/presence/positions", "/v1/presence/stays", "/v1/presence/trips",
        "/v1/presence/trips/{id}"}


async def test_a_day_ahead_is_empty_and_read(aiohttp_client: Any, world: World) -> None:
    ahead = NOW + timedelta(days=2)
    assert await _ask(aiohttp_client, world, since=ahead.isoformat(),
                      until=(ahead + timedelta(days=1)).isoformat()) == (
        "ok", {"items": [], "order": "since desc,id", "next_cursor": None, "complete": True})
