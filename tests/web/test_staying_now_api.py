"""The place a current position is at, and since when, by the rule of a stay."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.mobility import DWELL_CAP_MS
from nora.domain.presence import WireState
from nora.infra.sql import create_sql_engine
from nora.location.domain.places import place_handle
from nora.location.domain.saved_places import UnitPlace
from nora.memory.wire import SqlPastDays
from tests.web.past_days_world import HEADERS, NOW, ROAD, World, build_world, hour, ms

LAST = NOW - timedelta(minutes=10)
HOME = {"id": place_handle("c1", "p1"), "name": "Bob's", "kind": "home"}


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _bob_at_home(world: World, *, saved_in: str = "c1") -> None:
    await world.record_audience()
    await world.place("bob", kind="home", label="Bob's", saved_in=saved_in, saved_id="p1")
    await world.fixes("bob", hour(20), LAST)
    await world.staying("bob", hour(20), LAST)


async def _bob(aiohttp_client: Any, world: World) -> tuple[dict[str, Any], dict[str, Any]]:
    client = await aiohttp_client(world.app())
    body = await (await client.get("/v1/presence/positions", headers=HEADERS)).json()
    assert body["outcome"] == "ok"
    (bob,) = [i for i in body["payload"]["items"] if i["person"]["id"] == "bob"]
    assert bob["position"] is not None  # the position never depends on the stay
    return bob, body["from"]


def _since(item: dict[str, Any]) -> datetime | None:
    return item["since"] and datetime.fromisoformat(item["since"])


@pytest.mark.parametrize("newer", [False, True])
async def test_a_position_says_where_it_is_and_since_when(
    aiohttp_client: Any, engine: Any, newer: bool,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    if newer:  # than the stay is computed, which always runs a little behind
        await world.fixes("bob", NOW - timedelta(minutes=1), NOW - timedelta(minutes=1))
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], _since(bob), source["complete"]) == (HOME, hour(20), True)
    assert bob["since_at_least"] is False


async def _quiet_before(world: World, last: datetime) -> datetime:
    """Bob rests at home, and between `left` and `last` his phone says nothing."""
    left = last - timedelta(milliseconds=DWELL_CAP_MS + 60_000)
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "DELETE FROM presence_fixes WHERE person_id = 'bob' AND ts > :left"),
            {"left": ms(left)})
    await world.fixes("bob", left, left)
    await world.fixes("bob", last, last)
    await world.staying("bob", hour(20), left)
    return left


async def test_a_quiet_phone_at_rest_is_still_there(aiohttp_client: Any, engine: Any) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    await _quiet_before(world, NOW - timedelta(minutes=1))
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], _since(bob), source["failed"]) == (HOME, hour(20), [])


@pytest.mark.parametrize("why", ["elsewhere", "heard_elsewhere", "ended"])
async def test_somebody_who_may_have_moved_on_is_at_no_place(
    aiohttp_client: Any, engine: Any, why: str,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    last = NOW - timedelta(minutes=1)
    if why == "elsewhere":
        await world.fixes("bob", last, last, spot=ROAD)
    else:  # after a quiet in which another circle heard them, or that ended the stay
        left = await _quiet_before(world, last)
        if why == "heard_elsewhere":
            await world.fixes("bob", left + timedelta(minutes=9), last, circle="c2")
        else:
            async with engine.begin() as conn:
                await conn.execute(sa.text("UPDATE rollup_fold_state SET open_stay = NULL"))
            await world.stay("bob", hour(20), left, seen_by=())
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], bob["since"]) == (None, None)
    # Back at home the stay may go on or not, which is said; on the way there is none.
    assert source["failed"] == ([] if why == "elsewhere" else ["presence.stays"])


async def test_since_goes_back_only_as_far_as_the_audience_of_that_time(
    aiohttp_client: Any, engine: Any,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    await world.record_circles(hour(19), {"c1": ["alice", "carol"]})
    await world.record_circles(hour(30), {"c1": ["alice", "bob", "carol"]})
    bob, _ = await _bob(aiohttp_client, world)
    assert (bob["place"], _since(bob), bob["since_at_least"]) == (HOME, hour(30), True)


@pytest.mark.parametrize("known", ["unread", "denied"])
async def test_without_an_audience_for_it_a_position_has_no_place(
    aiohttp_client: Any, engine: Any, known: str,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    if known == "unread":
        await world.record_roster(hour(21), available=False)
    else:
        await world.record_policy(hour(21), location=False)
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], bob["since"]) == (None, None)
    # Null says «in no stay» only where nothing is said to have failed. That somebody may not
    # see it is not told here either.
    assert source["failed"] == (["presence.stays"] if known == "unread" else [])


async def test_a_place_another_circle_saved_is_not_named_now_either(
    aiohttp_client: Any, engine: Any,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world, saved_in="c2")
    bob, _ = await _bob(aiohttp_client, world)
    assert (bob["place"], _since(bob)) == (None, hour(20))


@pytest.mark.parametrize("fault", ["failed", "access_narrowed"])
async def test_a_stay_not_read_or_no_longer_allowed_leaves_the_position_alone(
    aiohttp_client: Any, engine: Any, fault: str,
) -> None:
    class _Faulty(SqlPastDays):
        async def episodes(self, *args: Any, **kwargs: Any) -> Any:
            if fault == "failed":
                raise RuntimeError("no rows today")
            found = await super().episodes(*args, **kwargs)
            world.circles.pop("c2")
            return found

    world = await build_world(engine, episodes=_Faulty(engine))
    world.circles["c2"] = frozenset({"alice", "bob"})
    await _bob_at_home(world)
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], bob["since"]) == (None, None)
    assert source["failed"] == ["presence.stays"]


@pytest.mark.parametrize("fault", ["computed_anew", "behind"])
async def test_a_stay_in_progress_is_not_told_while_its_day_is_not_computed(
    aiohttp_client: Any, engine: Any, fault: str,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    if fault == "computed_anew":
        await world.computed_anew()
    else:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE rollup_fold_state SET logical_now_ms = 1, open_stay = NULL"))
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], bob["since"], source["failed"]) == (None, None, ["presence.stays"])


async def test_since_begins_after_a_pause(aiohttp_client: Any, engine: Any) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    await world.shares("bob", WireState.SHARING_OFF, at=hour(40))
    await world.shares("bob", WireState.LIVE, at=hour(50))
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], _since(bob), source["failed"]) == (HOME, hour(50), [])
    assert bob["since_at_least"] is True


async def test_a_long_stay_is_told_for_seven_days_and_at_least(
    aiohttp_client: Any, engine: Any,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    began = NOW - timedelta(days=9)
    await world.record_audience(began - timedelta(days=1))
    await world.shares("bob", at=began - timedelta(days=1))
    await world.polled(began - timedelta(days=1), NOW)
    await world.fixes("bob", began, hour(20))
    await world.staying("bob", began, LAST)
    bob, _ = await _bob(aiohttp_client, world)
    assert (_since(bob), bob["since_at_least"]) == (NOW - timedelta(days=7), True)


@pytest.mark.parametrize(("off_m", "driving", "place"), [
    (90, False, "Cafe"), (110, False, None), (90, True, None)])
async def test_somebody_is_at_the_saved_place_whose_radius_holds_them(
    aiohttp_client: Any, engine: Any, off_m: int, driving: bool, place: str | None,
) -> None:
    async def grounds(viewer: str, _admitted: Any) -> list[UnitPlace]:
        assert viewer == "alice"
        return [UnitPlace(id=f"place:{name}", unit="family", name=name, lat=ROAD[0] + away,
                          lng=ROAD[1], radius_m=100.0, note=None, saved_by="alice", saved_at=NOW,
                          revision=1)
                for name, away in (("Far", 0.0016), ("Cafe", off_m / 111_195))]

    world = await build_world(engine, grounds=grounds)
    await world.record_audience()
    await world.fixes("bob", LAST, LAST, spot=ROAD)
    async with engine.begin() as conn:
        await conn.execute(sa.text("UPDATE presence_fixes SET is_driving = :on"), {"on": driving})
    bob, source = await _bob(aiohttp_client, world)
    assert ((bob["place"] or {}).get("name"), source["failed"]) == (place, [])


async def test_places_that_cannot_be_read_leave_the_position_and_are_said(
    aiohttp_client: Any, engine: Any,
) -> None:
    async def grounds(_viewer: str, _admitted: Any) -> Any:
        raise RuntimeError("no places today")

    world = await build_world(engine, grounds=grounds)
    await _bob_at_home(world)
    bob, source = await _bob(aiohttp_client, world)
    assert (bob["place"], source["failed"]) == (HOME, ["presence.places"])


async def _came(world: World, at: datetime) -> None:
    """The provider says since when Bob is where he is."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE presence_fixes SET arrived_ms = :at WHERE person_id = 'bob' AND ts = :last"),
            {"at": ms(at), "last": ms(LAST)})


@pytest.mark.parametrize(("why", "since", "at_least"), [
    ("unrecorded", 10, False), ("paused", 50, True), ("refused", 45, True),
    ("elsewhere", 60, True), ("later", 60, True), ("last_month", 68 - 7 * 24, True)])
async def test_the_providers_arrival_goes_before_what_was_seen_and_over_no_pause(
    aiohttp_client: Any, engine: Any, why: str, since: float, at_least: bool,
) -> None:
    """Our own record of who shares begins at sixty; Bob is there since ten, says the provider."""
    world = await build_world(engine)
    await _bob_at_home(world)
    await world.record_circles(hour(9), None)
    await world.record_circles(hour(60), {"c1": ["alice", "bob", "carol"]})
    if why == "paused":
        await world.shares("bob", WireState.SHARING_OFF, at=hour(40))
        await world.shares("bob", WireState.LIVE, at=hour(50))
    elif why == "refused":
        await world.record_policy(hour(30), location=False)
        await world.record_policy(hour(45))
    elif why == "elsewhere":
        await world.stay("bob", hour(11), hour(12), spot=ROAD)
    await _came(world, hour({"later": 61, "last_month": -700}.get(why, 10)))
    bob, _ = await _bob(aiohttp_client, world)
    assert (_since(bob), bob["since_at_least"]) == (hour(since), at_least)
    assert bob["place"] == HOME


async def test_a_short_gap_in_our_own_records_does_not_begin_a_stay_anew(
    aiohttp_client: Any, engine: Any,
) -> None:
    world = await build_world(engine)
    await _bob_at_home(world)
    await world.record_circles(hour(58), None)
    await world.record_circles(hour(59.6), {"c1": ["alice", "bob", "carol"]})
    bob, _ = await _bob(aiohttp_client, world)
    assert (_since(bob), bob["since_at_least"]) == (hour(20), False)
