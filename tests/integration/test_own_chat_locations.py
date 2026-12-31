"""Where somebody is and has been, asked in one's own web chat: Nora's own tools over the real
stores tell what that person's map shows them, and nothing else. Alice asks; Bob and Carol share
her circle and the one location room. Generated placeholders."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.agent.whereis import Circle
from nora.domain.api import Page, Read, ReadOutcome
from nora.domain.api import Scope as ReadScope
from nora.domain.api import ScopeKind as ReadScopeKind
from nora.domain.clearance import Clearance
from nora.domain.lineage import PRESENCE, LineageEntry, message
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.domain.presence import WireState
from nora.infra.sql import create_sql_engine
from nora.location import DaySources
from nora.location import wire as location_wire
from nora.location.adapters.tools.geo import _make__place_by_coordinate
from nora.location.adapters.tools.own_chat import in_own_chat
from nora.location.app.map_reads import MapReads
from nora.location.domain.positions import (
    CurrentPosition,
    PersonPosition,
    PlaceName,
)
from nora.memory import (
    ActAuthority,
    CreateClaim,
    before_the_model,
    corpus_kept_from,
    corpus_kept_from_outside,
)
from nora.memory import Scope as GraphScope
from nora.memory.app.act_scope import act_event
from nora.memory.wire import SqlPastDays
from nora.obs.metrics import Metrics
from nora.testing.geo import FakeReverseGeocoder
from tests.integration.portal_world import GROUP, OTHER, PERSON
from tests.integration.portal_world import UNIT as PORTAL_UNIT
from tests.integration.test_portal_turn_writes import Acts, Web, _wake
from tests.integration.test_portal_turn_writes import web as web
from tests.web.own_pages import Accounts, own_chat_tools, own_lineage
from tests.web.past_days_world import NOW, ROOM, UNIT, World, build_world, hour

pytestmark = pytest.mark.integration

HERE = (22.30, 114.17)
AFFILIATE = ("signal", "room-affiliate")
#: Everybody of the installation in one circle, as the file's circles name them.
EVERYBODY = Circle("c1", frozenset({"alice", "bob", "carol", "dora"}), tuple(
    PersonRef(one, one.title()) for one in ("alice", "bob", "carol", "dora")))


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        made = await build_world(engine)
        for one in ("alice", "bob", "carol"):
            await made.fixes(one, NOW - timedelta(minutes=4), NOW - timedelta(minutes=4), spot=HERE)
        yield made
    finally:
        await engine.dispose()


def _tools(
    world: World,
    *,
    asker: str = "alice",
    store: Any = None,
    circles: Any = None,
    mapped: bool = True,
    refresher: Any = None,
    made: list[MapReads] | None = None,
) -> dict[str, Callable[..., Any]]:
    async def current() -> Any:
        return dict(world.circles)

    lineage = own_lineage(
        world.bindings, world.authority, world.topology, circles=circles or current,
        rooms=lambda: [(room, unit, True) for room, unit in world.loc_units.items()],
        chats_in=UNIT)
    access = lineage._access

    async def places(_reach: Any) -> list[Any]:
        return [
            SimpleNamespace(
                id="p", name="Harbour Library", lat=HERE[0], lng=HERE[1], radius_m=100.0
            )
        ]

    reads = location_wire.map_reads(
        DaySources(
            episodes=SqlPastDays(world.engine),
            timezone="Asia/Hong_Kong",
            kept=timedelta(days=30),
            poll_gap_ms=900_000,
            together_radius_m=150.0,
            together_min_ms=600_000,
        ),
        store=store or world.presence,
        bindings=world.bindings,
        current_circles=circles or current,
        clearances=OwnPages(access, lineage).of_the_chat,
        grounds=places,
        clock=lambda: NOW,
    )
    if made is not None:
        made.append(reads)
    return own_chat_tools(
        lineage, asker, presence=world.presence, map_reads=reads if mapped else None,
        circles=(EVERYBODY,), refresher=refresher, clock=lambda: NOW, unit=UNIT)


@pytest.mark.parametrize("name", ["Alice", "Bob"])
async def test_oneself_and_somebody_who_shares_are_told_by_place_with_the_age(
    world: World, name: str,
) -> None:
    told = await _tools(world)["location_read"](person=name)

    assert (told["status"], told["person"], told["place"]) == ("ok", name, "Harbour Library")
    assert (told["age_seconds"], told["recorded_iso"]) == (240, "2026-12-20T19:56:00+08:00")
    assert "lat" not in told and "lng" not in told


async def test_somebody_is_found_there_by_their_first_name_and_two_are_asked_about(
    world: World,
) -> None:
    await world.bindings.set_display_name(person_id="bob", display_name="Bob Stone")
    assert (await _tools(world)["location_read"](person="Bob"))["person"] == "Bob Stone"

    await world.bindings.set_display_name(person_id="alice", display_name="Bob Reed")
    told = await _tools(world)["location_read"](person="Bob")
    assert (told["status"], sorted(told["could_be"])) == ("ambiguous", ["Bob Reed", "Bob Stone"])


async def test_yesterday_is_told_from_the_stays_and_trips_of_the_map(world: World) -> None:
    home = await world.place("alice", kind="home", label="Home", saved_in="c1", saved_id="p1")
    await world.stay("alice", hour(1), hour(9), place=home)
    await world.trip("alice", hour(9.5), hour(10))

    told = await _tools(world)["location_query"](what="day", date="2026-12-18")

    assert (told["status"], told["person"], told["date"]) == ("ok", "Alice", "2026-12-18")
    assert told["stays"] == [{"place": "Home", "from": "2026-12-18T01:00:00+08:00",
                              "to": "2026-12-18T09:00:00+08:00"}]
    assert [trip["left"] for trip in told["trips"]] == ["Home"]


async def _outsider(world: World) -> None:
    """Dora shares the circle, and with Alice a room of another unit alone."""
    await world.person("dora")
    await world.bindings.set_membership(person_id="dora", scope=Scope(
        ScopeKind.ROOM, room_scope_id(*ROOM)), member=False, source="authored")
    await world.opened(AFFILIATE, "dora", "alice")
    world.topology.units.add("affiliate")
    world.loc_units[AFFILIATE] = "affiliate"
    world.circles["c1"] |= {"dora"}
    await world.shares("dora")
    await world.fixes("dora", NOW - timedelta(minutes=4), NOW - timedelta(minutes=4), spot=HERE)
    await world.stay("dora", hour(1), hour(9))


async def test_nobody_is_called_unknown_there_while_nobody_can_say_who_shares(
    world: World,
) -> None:
    """The circles were read, and could not be when who may be told of them was asked."""
    asked = 0

    async def fails_the_second_time() -> Any:
        nonlocal asked
        asked += 1
        if asked == 2:
            raise RuntimeError("no answer")
        return dict(world.circles)

    told = await _tools(world, circles=fails_the_second_time)["location_read"](person="Bob")
    assert told["status"] == "unavailable"
    assert asked == 2


@pytest.mark.parametrize("ask", [
    ("location_read", {"person": "Dora"}),
    ("location_query", {"what": "day", "name": "Dora", "date": "2026-12-18"}),
    ("location_query", {"what": "places", "name": "Dora"}),
    ("routine_read", {"date": "2026-12-21", "from_hour": 9, "to_hour": 12, "name": "Dora"}),
])
async def test_somebody_the_map_does_not_show_reads_as_somebody_unknown(
    world: World, ask: tuple[str, dict[str, Any]],
) -> None:
    await _outsider(world)
    tool, arguments = ask
    told = await _tools(world)[tool](**arguments)
    unknown = await _tools(world)[tool](**{
        key: "Zed" if value == "Dora" else value for key, value in arguments.items()})

    assert told == unknown
    assert told["status"] == "refused"


async def test_a_person_of_an_affiliate_unit_is_told_what_their_own_map_shows(
    world: World,
) -> None:
    await _outsider(world)
    read = _tools(world, asker="dora")["location_read"]

    assert (await read(person="Bob"))["status"] == "refused"


async def test_who_left_the_circle_is_told_of_no_more(world: World) -> None:
    read = _tools(world)["location_read"]
    assert (await read(person="Bob"))["status"] == "ok"
    world.circles["c1"] = frozenset({"alice", "carol"})
    assert (await read(person="Bob"))["status"] == "refused"


async def test_somebody_who_paused_is_said_not_to_share_and_nothing_else(world: World) -> None:
    await world.shares("bob", WireState.SHARING_OFF, at=NOW - timedelta(minutes=1))
    await world.stay("bob", hour(1), hour(9))
    tools = _tools(world)

    now = await tools["location_read"](person="Bob")
    assert (now["status"], now["sharing"]) == ("ok", False)
    assert set(now) == {"status", "person", "sharing", "note"}
    past = await tools["location_query"](what="day", name="Bob", date="2026-12-18")
    assert past["status"] == "nothing_found" and "stays" not in past


async def test_what_cannot_be_read_is_unavailable_and_never_a_place(world: World) -> None:
    class Down:
        async def read_positions(self, _targets: Any) -> Any:
            raise ConnectionError("fixture: the store is down")

    async def no_circles() -> Any:
        raise ConnectionError("fixture: the collector is down")

    for tools in (_tools(world, store=Down()), _tools(world, circles=no_circles),
                  _tools(world, mapped=False)):
        for told in (await tools["location_read"](person="Bob"),
                     await tools["location_query"](what="day", name="Bob", date="2026-12-18")):
            assert told["status"] == "unavailable"
            assert "place" not in told and "stays" not in told


async def test_another_persons_habits_are_not_told(world: World) -> None:
    tools = _tools(world)
    for told in (await tools["location_query"](what="rhythm", name="Bob"),
                 await tools["routine_read"](date="2026-12-21", from_hour=9, to_hour=12,
                                             name="Bob")):
        assert told["status"] == "refused"


async def test_a_phone_is_asked_only_for_somebody_the_map_shows(world: World) -> None:
    asked: list[str] = []

    class Refresher:
        async def refresh(self, *, person_id: str) -> bool:
            asked.append(person_id)
            return True

    await _outsider(world)
    read = _tools(world, refresher=Refresher())["location_read"]
    await read(person="Dora")
    await read(person="Bob")
    assert asked == ["bob"]


@pytest.mark.parametrize(("tool", "asked", "whose"), [
    ("location_read", {"person": "Bob"}, {"bob"}),
    ("location_read", {"person": "Dora"}, set()),
    ("location_query", {"what": "day", "name": "me", "date": "2026-12-18"}, {"alice"}),
    ("location_query", {"what": "day", "name": "Bob", "date": "2026-12-18"}, {"bob"}),
    ("place_list", {}, {"alice"}),
])
async def test_what_is_told_there_rests_on_whose_whereabouts_it_is(
    world: World, tool: str, asked: dict[str, Any], whose: set[str],
) -> None:
    await _outsider(world)
    for one in ("alice", "bob"):
        home = await world.place(one, kind="home", label="Home", saved_in="c1", saved_id=one)
        await world.stay(one, hour(1), hour(9), place=home)
    with act_event("fixture-pass", ActAuthority("unit", room="portal:alice")):
        answer = await _tools(world)[tool](**asked)
        seen = before_the_model()
    assert answer["status"] == ("ok" if whose else "refused"), answer
    assert seen is not None and not seen.untold
    assert {entry for made_from in seen.records for entry in made_from.entries()} == {
        message("portal:alice"), *(LineageEntry(PRESENCE, one) for one in whose)}


async def test_a_place_told_there_is_kept_from_groups_and_outside_services(world: World) -> None:
    with act_event("fixture-pass", ActAuthority("unit")):
        await _tools(world)["location_read"](person="Bob")
        kept = corpus_kept_from(location=True), corpus_kept_from_outside()
    assert kept == ({"Harbour Library"}, {"Harbour Library"})


class _OneMap:
    """A map with its viewer and one other on it, both at one place."""

    async def list_positions(self, _viewer: str) -> Read[Page[PersonPosition]]:
        now = datetime.now(UTC)
        return Read(
            outcome=ReadOutcome.OK, observed_at=now, source="fixture",
            scope=ReadScope(kind=ReadScopeKind.SELF), payload=Page(tuple(
                PersonPosition(one, one, "sharing", CurrentPosition(
                    *HERE, 9.0, now, 0, False, False), place=PlaceName("p", "Harbour Library", None)
                ) for one in (PERSON, OTHER)), "person_id", None))


async def test_what_was_told_there_reaches_no_group_through_reflection(web: Web) -> None:
    async def shared() -> dict[str, frozenset[str]]:
        return {"c1": frozenset({PERSON, OTHER})}

    web.access._presence_accounts = Accounts(shared)
    for who in (PERSON, OTHER):
        await web.access._bindings.set_membership(
            person_id=who, scope=Scope(ScopeKind.ROOM, room_scope_id("signal", GROUP)),
            member=True, source="authored")
    rooms = tuple(replace(room, location=room.primary_id == GROUP)
                  for room in web.world.policy.conversations)
    web.world.policy = replace(web.world.policy, conversations=rooms, _by_id={
        (room.platform, room.primary_id): room for room in rooms})
    web.lineage = LineagePolicy.from_policy(web.world.policy, access=web.access)
    web.tools["lineage"] = web.lineage
    web.tools["map_reads"] = MapReads(_OneMap(), None, "Asia/Hong_Kong")
    model = Acts(("location_read", {"person": OTHER}))
    model.texts = ("Fixture, at the Harbour Library four minutes ago",)
    asked, (told,) = await web.say("Fixture where is the other one?", model)
    assert (told["status"], told.get("place")) == ("ok", "Harbour Library"), told

    kept = CreateClaim(
        id="claim:whereabouts", basis="inferred", reasoning="told", confidence="high",
        scope=GraphScope(PORTAL_UNIT, exposure=None), citations=(asked,),
        content={"text": "Was at the Harbour Library"})
    result = await web.admission().admit((kept,), _wake(), {asked})

    assert getattr(result.outcomes[0], "id", None) == "claim:whereabouts", result.outcomes
    assert await web.shown_in(GROUP, "claim:whereabouts") == set()
    assert "Harbour Library" not in await web.group_turn()


_ASKS = [
    ("location_read", "person", {}),
    ("location_query", "name", {"what": "day", "date": "2026-12-18"}),
]


async def _namesake(world: World) -> None:
    """Bob is called Alice too, and spent the day elsewhere."""
    await world.bindings.set_display_name(person_id="bob", display_name="Alice")
    await world.stay("alice", hour(1), hour(9))


@pytest.mark.parametrize("word", ["", "me", "I", "Myself", "我", "自己", " 「我」 "])
@pytest.mark.parametrize(("tool", "key", "more"), _ASKS)
async def test_oneself_is_meant_by_no_name_or_by_me_also_beside_a_namesake(
    world: World, tool: str, key: str, more: dict[str, Any], word: str,
) -> None:
    await _namesake(world)
    tools = _tools(world)

    named = await tools[tool](**{key: "Alice"}, **more)
    assert named["status"] == "ambiguous" and "«me»" in named["note"]
    told = await tools[tool](**{key: word}, **more)
    assert (told["status"], told["person"]) == ("ok", "Alice")


async def test_ones_own_habits_are_asked_for_the_viewer_and_no_namesake(world: World) -> None:
    await _namesake(world)
    asked: list[Any] = []

    async def habit(**arguments: Any) -> dict[str, Any]:
        asked.append(arguments["name"])
        return {"status": "ok", "note": "Fixture."}

    async def read() -> tuple[Circle, ...]:
        return (Circle("c1", frozenset({"alice", "bob"}), (
            PersonRef("alice", "Alice"), PersonRef("bob", "Alice"))),)

    async def viewer() -> PersonRef:
        return PersonRef("alice", "Alice")

    async def clearance() -> Clearance:
        return Clearance(frozenset(), frozenset(), unit=True, oneself="alice",
                         located=(frozenset({"alice", "bob"}),))

    own = in_own_chat(
        SimpleNamespace(metrics=Metrics(), clearance=clearance,
                        _been_everyone=frozenset({"everyone", "大家"})),
        SimpleNamespace(own_chat=True, read=read, viewer=viewer),
        dict.fromkeys(("location_read", "location_query", "routine_read"), habit))
    for word in (None, "me", "everyone"):
        assert (await own["location_query"](what="rhythm", name=word))["status"] == "ok"
        assert (await own["routine_read"](name=word))["status"] == "ok"
    assert asked == [None] * 6
    assert "alone" in (await own["routine_read"](name="everyone"))["note"]


@pytest.mark.parametrize(("tool", "key", "more"), _ASKS)
async def test_everyone_is_answered_with_the_asker_alone_and_says_so(
    world: World, tool: str, key: str, more: dict[str, Any],
) -> None:
    await world.stay("alice", hour(1), hour(9))
    tools = _tools(world)
    for word, said in (("everyone", True), ("大家", True), ("me", False)):
        told = await tools[tool](**{key: word}, **more)
        assert (told["status"], told["person"]) == ("ok", "Alice")
        assert ("alone, not of everyone" in told["note"]) is said


async def test_a_pause_between_the_reads_of_a_day_gives_nothing(world: World) -> None:
    await world.stay("bob", hour(1), hour(9))
    reads: list[MapReads] = []
    ask = _tools(world, made=reads)["location_query"]
    day = {"what": "day", "name": "Bob", "date": "2026-12-18"}
    assert (await ask(**day))["status"] == "ok"
    trips = reads[0].days.trips

    async def paused_first(*args: Any, **kwargs: Any) -> Any:
        await world.shares("bob", WireState.SHARING_OFF, at=NOW - timedelta(minutes=1))
        return await trips(*args, **kwargs)

    reads[0].days.trips = paused_first  # type: ignore[method-assign]
    told = await ask(**day)
    assert told["status"] == "unavailable" and "stays" not in told


@pytest.mark.parametrize("own", [True, False])
async def test_a_street_looked_up_there_is_kept_from_groups_as_a_place_is(own: bool) -> None:
    street = "128 Generated Harbour Promenade, Fixture District, Example City"

    look = _make__place_by_coordinate(SimpleNamespace(
        geocoder=FakeReverseGeocoder(street), metrics=Metrics(), _disclosed_live_addresses=set(),
        circle_reader=SimpleNamespace(own_chat=own)))
    with act_event("fixture-pass", ActAuthority("unit")):
        assert (await look(1.0, 2.0))["address"] == street
        assert (street in corpus_kept_from(location=True)) is own
