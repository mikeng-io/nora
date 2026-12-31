"""Web tests for `presence` `activity`: whom it tells of, that what cannot be told never reads as
nothing done, and that no MCP client finds it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.domain.api import Caller, CallerKind
from nora.domain.lineage import PLAY
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.people import ActivityReads, activity_route
from nora.testing.managed import FakeBindingStore
from nora.web.v1 import build_door
from tests.web.outside_door import client_of

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)
PATH = "/v1/presence/activity?unit=north"
SINCE, UNTIL = "2027-01-01T08:00:00Z", "2027-01-01T11:00:00Z"
WINDOW = f"&since={SINCE}&until={UNTIL}"


def seen(person: str, *activities: tuple[str, str], source: str = "steam") -> dict[str, Any]:
    return {"person": person, "source": source, "visibility": "observed",
            "availability": "online", "observed_at": NOW.isoformat(),
            "activities": [{"kind": kind, "title": title} for kind, title in activities]}


def unseen(person: str, why: str, source: str = "steam") -> dict[str, Any]:
    return {"person": person, "source": source, "visibility": why}


@dataclass
class Recorded:
    rows: list[dict[str, Any]] = field(default_factory=list)
    told: dict[str, Any] = field(default_factory=dict)
    asked: list[Any] = field(default_factory=list)
    during: Any = None

    async def live(self, unit: str, people: Mapping[str, str], now: datetime) -> Any:
        self.asked.append((unit, set(people)))
        if self.during is not None:
            self.during()
        return [row for row in self.rows if row["person"] in people]

    async def page_timeline(
        self, unit: str, viewer: str, people: Mapping[str, str], now: datetime,
        start: datetime, end: datetime,
    ) -> Any:
        self.asked.append((unit, viewer, set(people), start, end))
        return self.told


@dataclass
class World:
    recorded: Recorded = field(default_factory=Recorded)
    bindings: FakeBindingStore = field(default_factory=FakeBindingStore)
    #: Whose play the viewer may be told of in `north`; None, nobody can say.
    open: set[str] | None = field(default_factory=lambda: {"alice", "bob"})
    client: Any = None

    async def whose(self, kind: str, person: str, unit: str) -> frozenset[str]:
        assert (kind, person) == (PLAY, "alice")
        if self.open is None:
            raise RuntimeError("who is in a room could not be read")
        return frozenset(self.open) if unit == "north" else frozenset()

    async def get(self, path: str) -> tuple[int, Any]:
        response = await self.client.get(path, headers={"Authorization": "Bearer generated"})
        return response.status, await response.json()

    async def page(self, path: str) -> dict[str, Any]:
        status, body = await self.get(path)
        assert (status, body["outcome"]) == (200, "ok"), body
        page: dict[str, Any] = body["payload"]
        return page

    async def serve(self, aiohttp_client: Any, caller: Caller, *, wired: bool = True) -> None:
        async def identify(_token: str) -> Caller:
            return caller

        self.client = await aiohttp_client(build_door(
            routes=(activity_route(ActivityReads(
                readings=self.recorded if wired else None, bindings=self.bindings,
                whose=self.whose, clock=lambda: NOW,
                screen=lambda text: "kept back" if "secret" in text else None)),),
            identify=identify, record=lambda *_: None, trace_id=lambda: None))


ALICE = Caller(CallerKind.PERSON, person_id="alice", session_id="sess-alice")


@pytest.fixture
async def world(aiohttp_client: Any) -> World:
    made = World()
    for person in ("alice", "bob", "carol"):
        made.bindings.people[person] = ManagedPerson(
            person, PersonLifecycle.ACTIVE, display_name=person.title())
    await made.serve(aiohttp_client, ALICE)
    return made


async def test_what_people_do_now_is_told_with_who_and_where_it_was_seen(world: World) -> None:
    world.recorded.rows = [
        seen("bob", ("playing", "Generated Game"), ("custom", "a secret")), seen("alice")]
    page = await world.page(PATH)
    assert page["complete"] is True
    alice, bob = page["items"]
    assert (alice["person"], alice["activities"]) == ({"id": "alice", "name": "Alice"}, [])
    assert (bob["platform"], bob["availability"]) == ("steam", "online")
    assert datetime.fromisoformat(bob["observed_at"]) == NOW
    assert [(one["kind"], one["title"]) for one in bob["activities"]] == [
        ("playing", "Generated Game"), ("custom", None)]
    kept = await world.page(f"{PATH}&kind=playing")
    assert [(one["person"]["id"], len(one["activities"])) for one in kept["items"]] == [("bob", 1)]


async def test_hidden_unlinked_and_unread_are_one_and_the_same(world: World) -> None:
    answers = []
    for why in ("private_hidden", "not_linked", "unavailable"):
        world.recorded.rows = [seen("alice"), unseen("bob", why)]
        page = await world.page(PATH)
        assert [item["person"]["id"] for item in page["items"]] == ["alice"]
        status, body = await world.get(f"{PATH}&person=bob")
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
        answers.append(page)
    world.recorded.rows = [seen("alice")]  # and nothing of him came back at all
    answers.append(await world.page(PATH))
    assert answers[0]["complete"] is False and all(one == answers[0] for one in answers)


async def test_whoever_is_not_open_to_the_viewer_reads_as_nobody(world: World) -> None:
    world.recorded.rows = [seen("alice"), seen("bob"), seen("carol")]
    assert {item["person"]["id"] for item in (await world.page(PATH))["items"]} == {"alice", "bob"}
    world.recorded.asked.clear()
    for path in (f"{PATH}&person=carol", f"{PATH}&person=nobody", f"{PATH}&person=carol{WINDOW}",
                 "/v1/presence/activity?unit=elsewhere"):
        status, body = await world.get(path)
        assert (status, body["outcome"], body["payload"]) == (200, "nothing_found", None), path
    assert world.recorded.asked == []  # no source was asked about them
    world.bindings.people["bob"] = ManagedPerson("bob", PersonLifecycle.SUSPENDED)
    assert {item["person"]["id"] for item in (await world.page(PATH))["items"]} == {"alice"}


async def test_what_was_closed_while_it_was_read_is_not_released(world: World) -> None:
    world.recorded.rows = [seen("alice"), seen("bob")]
    world.recorded.during = lambda: world.open and world.open.discard("bob")
    assert {item["person"]["id"] for item in (await world.page(PATH))["items"]} == {"alice"}


async def test_what_nobody_can_say_is_unavailable(world: World, aiohttp_client: Any) -> None:
    world.open = None
    for path in (PATH, PATH + WINDOW):
        assert (await world.get(path))[0] == 503
    world.open = {"alice", "bob"}
    world.recorded.told = {"status": "unavailable", "timeline": [], "coverage": []}
    assert (await world.get(PATH + WINDOW))[0] == 503
    await world.serve(aiohttp_client, ALICE, wired=False)
    for path in (PATH, PATH + WINDOW):
        status, body = await world.get(path)
        assert (status, body["outcome"]) == (503, "unavailable")
    # Even then nobody else is told of.
    assert (await world.get(f"{PATH}&person=carol"))[1]["outcome"] == "nothing_found"


async def test_the_past_is_told_with_what_is_known_of_each_end(world: World) -> None:
    at = NOW - timedelta(hours=3)
    of = {"person": "bob", "source": "steam", "title": "Generated Game", "start": at.isoformat()}
    world.recorded.told = {
        "status": "ok",
        "timeline": [
            {**of, "kind": "playing", "event": "session", "end": None, "coverage": "partial",
             "last_confirmed_at": at.isoformat(), "end_confirmed": False},
            {**of, "kind": "unlock", "event": "milestone", "end": None}],
        "coverage": [{"person": who, "source": "steam", "coverage": "covered"}
                     for who in ("alice", "bob")]}
    page = await world.page(PATH + WINDOW)
    idle, item = page["items"]
    assert (idle["person"]["id"], idle["activities"]) == ("alice", [])
    assert (page["complete"], item["availability"], item["observed_at"]) == (True, None, None)
    playing, milestone = item["activities"]
    assert (playing["kind"], playing["until"], playing["coverage"], playing["end_confirmed"]) == (
        "playing", None, "partial", False)
    assert (milestone["kind"], milestone["coverage"]) == ("milestone", None)
    assert world.recorded.asked == [(
        "north", "alice", {"alice", "bob"}, datetime.fromisoformat(SINCE),
        datetime.fromisoformat(UNTIL))]
    world.recorded.told["coverage"][0]["coverage"] = "not_linked"
    assert (await world.page(PATH + WINDOW))["complete"] is False
    # A day that isn't over is told until now.
    await world.page(f"{PATH}&since={SINCE}&until=2027-01-02T00:00:00Z")
    assert world.recorded.asked[-1][-1] == NOW


async def test_a_quiet_window_leaves_out_only_whom_nobody_could_watch(world: World) -> None:
    def told(alice: str, bob: str) -> dict[str, Any]:
        return {"status": "unavailable", "timeline": [], "coverage": [
            {"person": who, "source": "steam", "coverage": state}
            for who, state in (("alice", alice), ("bob", bob))]}

    answers = []
    for why in ("not_linked", "unavailable", "partial"):
        world.recorded.told = told("covered", why)
        answers.append(await world.page(PATH + WINDOW))
        world.recorded.told = told(why, why)
        assert (await world.get(PATH + WINDOW))[0] == 503
    assert all(one == answers[0] for one in answers)
    [idle] = answers[0]["items"]
    assert (idle["person"]["id"], idle["activities"], answers[0]["complete"]) == (
        "alice", [], False)
    world.recorded.told = told("covered", "covered") | {"status": "nothing_found"}
    both = await world.page(PATH + WINDOW)
    assert (len(both["items"]), both["complete"]) == (2, True)
    assert (await world.page(f"{PATH}&kind=playing{WINDOW}"))["items"] == []  # as it is of now


@pytest.mark.parametrize("asked", [
    f"&since={SINCE}", f"&until={UNTIL}", f"&since={UNTIL}&until={SINCE}",
    "&since=2026-12-01T00:00:00Z&until=2026-12-09T00:00:00Z",
    "&since=2027-01-02T00:00:00Z&until=2027-01-03T00:00:00Z", "&kind=sleeping",
])
async def test_a_window_that_is_none_is_a_bad_request(world: World, asked: str) -> None:
    assert (await world.get(PATH + asked))[0] == 400
    assert world.recorded.asked == []


async def test_a_unit_has_to_be_named(world: World) -> None:
    assert (await world.get("/v1/presence/activity"))[0] == 400


async def test_no_mcp_client_finds_it(world: World, aiohttp_client: Any) -> None:
    world.recorded.rows = [seen("alice")]
    await world.serve(aiohttp_client, client_of("alice"))
    for path in (PATH, PATH + WINDOW):
        assert await world.get(path) == (404, {"error": "not_found"})
    assert "/v1/presence/activity" not in (await world.get("/v1/contract"))[1]["paths"]
    assert world.recorded.asked == []
