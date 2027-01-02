"""`presence` `activity` over the real store and graph: what a page of one person is told of the
play of others, by the same Clearance as every other page of theirs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from nora import memory
from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.app.activity import DigitalActivity
from nora.domain.api import Caller, CallerKind
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount
from nora.infra.sql.engine import create_sql_engine
from nora.people import ActivityReads, activity_route
from nora.persons import Persons
from nora.web.v1 import build_door
from tests.builders import HONG_KONG
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_digital_activity import DIRECT, GAME, ROOMS, World, at, observation

PAGE = "/v1/presence/activity?unit="


@dataclass
class Page:
    """The door of whoever `viewer` is now, over what `world` collected."""

    world: World
    bindings: Any
    views: Any
    graph: Any
    client: Any = None
    viewer: str = "a"

    async def ask(self, viewer: str, path: str) -> tuple[int, Any]:
        self.viewer = viewer
        response = await self.client.get(
            PAGE + path, headers={"Authorization": "Bearer generated"})
        return response.status, await response.json()

    async def people(self, viewer: str, path: str) -> set[str]:
        status, body = await self.ask(viewer, path)
        assert (status, body["outcome"]) == (200, "ok"), body
        return {item["person"]["id"] for item in body["payload"]["items"]}


@pytest.fixture
async def page(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[Page]:
    """`a` and `b` share a group of `north`, `b` and `c` another; `c` is alone with `a` in
    `south`."""
    engine = create_sql_engine(clean_pg_url)
    try:
        world = World(engine, source="steam")
        policy = world.policy
        bindings, access = managed_member_access(Persons(
            world.persons.by_person,
            {held: who for held, who in world.persons.index.items() if held[0] == "signal"},
        ), policy=policy)
        for person in "abc":
            game = Identifier("steam", "steam_id", person)
            bindings.accounts[f"steam-{person}"] = ManagedAccount(
                f"steam-{person}", person, "steam", frozenset({game}), AccountState.BOUND)
            bindings.owners[game] = f"steam-{person}"
        lineage = LineagePolicy.from_policy(policy, access=access)
        rooms = {("signal", key): unit for key, (unit, _) in ROOMS.items() if key != DIRECT}

        async def viewed(person: str) -> Any:
            mine = {room: unit for room, unit in rooms.items() if person in ROOMS[room[1]][1]}
            return SimpleNamespace(
                units=frozenset(mine.values()), rooms=frozenset(mine), direct_units=frozenset(),
                room_units=MappingProxyType(mine))

        graph = memory.wire.graph_query_engine(engine, access, lineage, viewer_access=viewed,
                                               zone=HONG_KONG)
        made = Page(world, bindings, access._authority, graph)
        reads = ActivityReads(
            readings=DigitalActivity(
                world.store, access, graph, names=("steam",)),
            bindings=bindings, whose=OwnPages(access, lineage).whose, screen=lambda _: None,
            clock=lambda: world.now)

        async def identify(_token: str) -> Caller:
            return Caller(CallerKind.PERSON, person_id=made.viewer, session_id="generated")

        made.client = await aiohttp_client(build_door(
            routes=(activity_route(reads),), identify=identify, record=lambda *_: None,
            trace_id=lambda: None))
        yield made
    finally:
        await engine.dispose()


def window(since: int, until: int) -> str:
    return "".join(f"&{name}={at(second).isoformat().replace('+00:00', 'Z')}" for name, second in (
        ("since", since), ("until", until)))


async def _played(page: Page) -> None:
    """Everybody plays for eight minutes, seen each minute."""
    for person in "abc":
        await page.world.feed(*(observation(person, second, GAME, source="steam")
                                for second in range(1, 482, 60)))


async def _feed_quiet_but_b_played(page: Page, why: str) -> None:
    """`a` and `c` do nothing for 18 minutes; `b` plays for eight, and then hides or is unread."""
    for second in range(1, 1082, 60):
        await page.world.feed(*(observation(person, second, source="steam") for person in "ac"))
        if second <= 481:
            await page.world.feed(observation("b", second, GAME, source="steam"))
        elif why == "hidden":
            await page.world.feed(
                observation("b", second, visibility="private_hidden", source="steam"))


async def test_the_units_people_are_told_of_and_nobody_from_outside(page: Page) -> None:
    await _played(page)
    for asked in ("", window(0, 480)):
        # What is played is the unit's: `c` shares no group with `a` there.
        assert await page.people("a", "north" + asked) == {"a", "b", "c"}
        assert await page.people("a", "south" + asked) == {"a", "c"}
        assert await page.people("b", "north&person=a" + asked) == {"a"}
        for viewer, where in (("b", "south"), ("d", "north"), ("a", "nowhere"),
                              ("a", "south&person=b"), ("a", "north&person=d")):
            status, body = await page.ask(viewer, where + asked)
            assert (status, body["outcome"], body["payload"]) == (200, "nothing_found", None)


async def test_a_session_is_told_as_it_was_watched(page: Page) -> None:
    await _played(page)
    _, body = await page.ask("a", "north&person=b" + window(0, 480))
    [item] = body["payload"]["items"]
    [played] = item["activities"]
    assert (item["platform"], played["kind"], played["title"], played["until"]) == (
        "steam", "playing", "Generated Game", None)
    assert played["since"].startswith("2026-02-01T00:00:01")
    _, now = await page.ask("a", "north&person=b")
    [live] = now["payload"]["items"]
    assert [one["title"] for one in live["activities"]] == ["Generated Game"]
    assert live["availability"] == "online"


async def test_an_outage_and_what_somebody_hides_are_never_told_as_nothing(page: Page) -> None:
    await _played(page)
    await page.world.feed(observation("b", 500, visibility="private_hidden", source="steam"))
    assert "b" not in await page.people("a", "north")
    assert (await page.ask("a", "north&person=b"))[0] == 503
    page.world.now = at(480) + timedelta(hours=2)
    assert (await page.ask("a", "north"))[0] == 503  # nobody was asked for two hours
    late = window(5400, 7200)
    assert (await page.ask("a", "north&person=a" + late))[0] == 503


@pytest.mark.parametrize("why", ["unlinked", "hidden"])
async def test_a_quiet_window_tells_of_whoever_was_watched(page: Page, why: str) -> None:
    for second in range(1, 482, 60):
        await page.world.feed(*(observation(person, second, source="steam") for person in "ac"))
        if why == "hidden":
            await page.world.feed(
                observation("b", second, visibility="private_hidden", source="steam"))
    if why == "unlinked":
        del page.bindings.accounts["steam-b"]
        del page.bindings.owners[Identifier("steam", "steam_id", "b")]
    quiet = window(60, 480)
    status, body = await page.ask("a", "north" + quiet)
    assert (status, body["outcome"]) == (200, "ok"), body
    assert body["payload"]["complete"] is False
    assert [(item["person"]["id"], item["activities"]) for item in body["payload"]["items"]] == [
        ("a", []), ("c", [])]
    assert (await page.ask("a", "north&person=b" + quiet))[0] == 503  # nobody asked about at all


@pytest.mark.parametrize("why", ["unlinked", "hidden", "unread"])
async def test_what_was_last_seen_before_the_window_does_not_give_away_who_hides(
    page: Page, why: str,
) -> None:
    await _feed_quiet_but_b_played(page, why)
    if why == "unlinked":
        del page.bindings.accounts["steam-b"]
        del page.bindings.owners[Identifier("steam", "steam_id", "b")]
    later = window(660, 1080)
    status, body = await page.ask("a", "north" + later)
    assert (status, body["payload"]["complete"]) == (200, False), body
    assert [(item["person"]["id"], item["activities"]) for item in body["payload"]["items"]] == [
        ("a", []), ("c", [])]
    assert (await page.ask("a", "north&person=b" + later))[0] == 503
    if why != "unlinked":  # while it was seen, it is told
        assert "b" in await page.people("a", "north" + window(60, 480))


async def test_whoever_leaves_the_unit_is_told_nothing_more_of_it(page: Page) -> None:
    await _played(page)
    assert "b" in await page.people("a", "north")
    page.views.down = True
    for asked in ("north", "north" + window(0, 480)):
        assert (await page.ask("a", asked))[0] == 503  # who may look could not be read
    page.views.down = False
    page.views._policy = None  # and now nobody may
    assert (await page.ask("a", "north"))[1]["outcome"] == "nothing_found"


async def test_the_graph_itself_gives_a_member_no_session_of_a_unit_they_are_not_in(
    page: Page,
) -> None:
    await _played(page)

    async def sessions(viewer: str, unit: str) -> set[str]:
        """Whoever's sessions a read asked about everybody gives, whoever asked it."""
        async with page.graph.open_member(
            unit, viewer, memory.GraphReadTime(page.world.now),
            memory.GraphReadBudget(128, 128, 128, 128, 10),
        ) as read:
            return {row.image["person_id"] async for row in read.activity_rows(
                frozenset("abc"), at(0), at(480))}

    assert await sessions("a", "north") == {"a", "b", "c"}
    assert await sessions("b", "south") == await sessions("d", "north") == set()
