"""Saved places over a real database: the door's reads and operations with the collector's own
store beside them. A test changes who is in which unit, room and circle."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.domain.api import Caller, CallerKind
from nora.domain.asked_about import AboutReference, AskedAbout
from nora.domain.changes import decode_change
from nora.domain.identity import Identifier, room_handle
from nora.domain.lineage import room_key
from nora.domain.managed import (
    AccountState,
    CheckResult,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    allowed,
    check_denied,
    split_room_scope_id,
)
from nora.domain.managed import room_scope_id as scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.domain.presence import SavedPlace
from nora.infra.sql.changes import CHANGES_CHANNEL
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import connect_listener, create_sql_engine, listen_dsn
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, ROLLUP_BUILD
from nora.location import place_operations_route, places_route, told_place_ids
from nora.location.domain.places import place_handle
from nora.location.domain.saved_places import ProvidedPlace
from nora.location.wire import DoorPlaces, asked_about, door_places
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.web.v1 import build_door
from tests.infra.test_item_registration import _FixedRevisions
from tests.web.outside_door import outside
from tests.web.own_pages import own_pages

UNIT, ELSEWHERE = "family", "work"
ROOM = ("signal", "room-1")
SECOND = ("signal", "room-2")
CIRCLE, OTHER = "circle-1", "circle-2"
PEOPLE = ("ada", "ben", "cleo", "dan")
GONE = "place:0123456789ab"


def handle(room: tuple[str, str]) -> str:
    return room_handle(room_key(*room))


@dataclass
class World:
    """ada, ben and cleo are of one unit. ada and ben share a circle; cleo has one of her own. dan
    is of another unit."""

    engine: Any
    store: PresenceStore
    bindings: FakeBindingStore
    circles: dict[str, set[str]]
    rooms: dict[tuple[str, str], set[str]]
    units: dict[tuple[str, str], str | None]
    members: dict[str, set[str]]
    between: Callable[[], None] | None = None
    unreadable: bool = False
    asked: int = 0
    places: DoorPlaces = field(init=False)
    pages: Any = None
    client: Any = None

    async def clearances(self, person: str, unit: str | None = None) -> Any:
        """What the person's own pages may show them."""
        self.asked += 1  # a read asks a second time
        if self.asked == 2 and self.between is not None:
            self.between()
        return await self.pages(person, unit)

    async def check_many(self, questions: Any) -> tuple[CheckResult, ...]:
        """Who may view a room, by `rooms`; no other question is asked of it here."""
        return tuple(allowed() if one.person_id in self.rooms.get(
            split_room_scope_id(one.scope.id), ()) else check_denied() for one in questions)

    async def current_circles(self) -> Mapping[str, frozenset[str]]:
        if self.unreadable:
            raise RuntimeError("circles are unavailable")
        return {circle: frozenset(people) for circle, people in self.circles.items()}

    async def member_units(self, person: str) -> tuple[str, ...]:
        return tuple(sorted(unit for unit, people in self.members.items() if person in people))

    async def get(self, person: str, path: str) -> tuple[int, dict[str, Any]]:
        self.asked = 0
        resp = await self.client.get(path, headers={"Authorization": f"Bearer {person}"})
        return resp.status, await resp.json()

    async def names(self, person: str) -> list[str]:
        status, body = await self.get(person, "/v1/presence/places")
        assert (status, body["outcome"]) == (200, "ok")
        return sorted(item["name"] for item in body["payload"]["items"])

    async def do(self, person: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self.asked = 0
        resp = await self.client.post("/v1/intake/operations", json=body,
                                      headers={"Authorization": f"Bearer {person}"})
        return resp.status, await resp.json()

    async def saved(
        self, person: str = "ada", name: str = "Climbing hall", **more: Any,
    ) -> dict[str, Any]:
        _, body = await self.do(person, save(name, **more))
        assert body["outcome"] == "complete", body
        return body["payload"]

    async def provider_lists(self, *places: SavedPlace, circle: str = CIRCLE) -> None:
        """The collector's hourly snapshot of a circle."""
        await self.store.replace_places(circle_id=circle, places=list(places),
                                        observed_persons=sorted(self.circles[circle]))


def provided(name: str, place_id: str, circle: str = CIRCLE) -> SavedPlace:
    return SavedPlace(circle_id=circle, place_id=place_id, name=name, lat=22.3, lng=114.2,
                      radius_m=100.0, updated_ms=1_795_000_000_000)


def save(name: str = "Climbing hall", unit: str = UNIT, **more: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": "save_place", "unit": unit, "name": name,
            "coordinate": {"latitude": 22.31, "longitude": 114.17}, **more}


def alter(kind: str, subject: str, revision: int, **more: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": kind, "subject": subject, "revision": revision, **more}


def said(answer: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any]]:
    """An answer without what tells two requests apart: their ids and the moment."""
    status, body = answer
    payload = body["payload"] and {
        key: value for key, value in body["payload"].items()
        if key not in ("id", "subject", "recorded_at")}
    return status, {**body, "when": None, "payload": payload}


def _registration() -> SqlItemRegistration:
    rooms = tuple(Conversation(platform, frozenset({room}), frozenset(PEOPLE), primary_id=room,
                               unit=UNIT) for platform, room in (ROOM, SECOND))
    people = Persons({p: PersonRef(p, p.title()) for p in PEOPLE}, {},
                     life360=(Life360Membership("ada", "m-ada", CIRCLE),))
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    return SqlItemRegistration(RegistrationScope(policy, people), _FixedRevisions())


def _primary(_platform: str, room: str) -> str:
    return "room-1" if room == "room-1-before" else room


def _identify(authorization: str | None) -> Caller | None:
    name = (authorization or "").removeprefix("Bearer ")
    return Caller(kind=CallerKind.PERSON, person_id=name) if name else None


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    bindings = FakeBindingStore()
    for person in PEOPLE:
        await bindings.register(
            person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=person.title()),
            account=ManagedAccount(f"acct-{person}", person, "signal",
                                   frozenset({Identifier("signal", "uuid", f"u-{person}")}),
                                   AccountState.BOUND))
        if person != "dan":
            await bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, scope_id(*ROOM)), member=True,
                source="authored")
    registration = _registration()
    made = World(
        engine=engine, bindings=bindings,
        store=PresenceStore(engine, registration=registration,
                            aggregate_graph=SqlCognitiveGraph(engine)),
        circles={CIRCLE: {"ada", "ben"}, OTHER: {"cleo"}},
        rooms={ROOM: {"ada", "ben", "cleo"}}, units={ROOM: UNIT, SECOND: UNIT},
        members={UNIT: {"ada", "ben", "cleo"}, ELSEWHERE: {"dan"}})
    made.pages = own_pages(
        bindings, made, FakeTopologySource(), circles=made.current_circles, rooms=lambda: [
            (room, made.units.get(room) or UNIT, made.units.get(room) is not None)
            for room in made.rooms])
    made.places = door_places(
        engine, positions=made.store, bindings=bindings, member_units=made.member_units,
        clearances=made.clearances, current_circles=made.current_circles,
        location_unit=lambda platform, room: made.units.get((platform, room)))
    app: web.Application = build_door(
        routes=(places_route(made.places.reads, lambda _p, _r: "Family", _primary, lambda: UNIT),),
        identify=_identify,
        record=lambda *_a: None, trace_id=lambda: None,
        operations=(place_operations_route(made.places.operations),))
    made.client = await aiohttp_client(app)
    yield made
    await engine.dispose()


async def _learn_home(world: World, person: str, place_id: str) -> None:
    """The current rollup says `person` lives at the provider's place."""
    at = datetime(2026, 12, 1, tzinfo=UTC)
    ms, key = int(at.timestamp() * 1000), f"generated-home-{person}"
    async with world.engine.begin() as conn:
        build = await conn.scalar(sa.select(ROLLUP_BUILD.c.id)) or await conn.scalar(
            sa.insert(ROLLUP_BUILD).values(code_version="generated", params_sha256="generated",
                                           status="current", through_ms=ms, detail={},
                                           ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="presence_derived_places"))
        await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=person, circle_id=CIRCLE, lat=22.3, lng=114.2, radius_m=50.0,
            source_kind="home", place_confidence=0.9, saved_place_id=place_id,
            first_seen_ts=ms, last_seen_ts=ms, build_id=build, build_lineage={}, lineage={},
            graph_id=key, unit=UNIT, identities=[person], exposure="location", occurred_at=at,
            asserted_at=at, valid_from=at, valid_to=at))


async def test_another_area_is_told_the_ids_of_places_the_viewer_sees_and_of_no_home(
    world: World,
) -> None:
    await world.provider_lists(provided("Home", "p-home"), provided("Pier", "p-pier"))
    hall = (await world.saved())["subject"]
    asked = [(CIRCLE, "p-home"), (CIRCLE, "p-pier"), ("", hall), (CIRCLE, "p-none"), ("", GONE)]
    ids = told_place_ids(world.places.reads)
    seen = {("", hall): hall, (CIRCLE, "p-pier"): place_handle(CIRCLE, "p-pier")}
    assert await ids("ada", asked) == {
        **seen, (CIRCLE, "p-home"): place_handle(CIRCLE, "p-home")}
    await _learn_home(world, "ben", "p-home")
    await _shares(world, "ben", "live", 1)
    assert await ids("ada", asked) == seen
    # She shares with nobody of the circle: it is a place of her unit, and she hears of no home.
    assert await ids("cleo", asked) == {
        **seen, (CIRCLE, "p-home"): place_handle(CIRCLE, "p-home")}
    assert await ids("dan", asked) == {}


async def test_somebody_without_a_name_is_never_shown_by_their_id(world: World) -> None:
    """Nor where they live: the page has its own word for a person whose name is null."""
    await world.bindings.set_display_name(person_id="ada", display_name="")
    await world.provider_lists(provided("Home", "p-home"))
    await _learn_home(world, "ada", "p-home")
    await _shares(world, "ada", "live", 1)
    await world.saved()
    _, body = await world.get("ben", "/v1/presence/places")
    unnamed = {"id": "ada", "name": None}
    shown = {place["name"]: (place["saved_by"], place["people"])
             for place in body["payload"]["items"]}
    assert shown == {"Climbing hall": (unnamed, []), "Home": (None, [unnamed])}


async def _shares(world: World, person: str, state: str, at_ms: int) -> None:
    await world.store.record_member_state(
        circle_id=CIRCLE, person_id=person, state=state, at_ms=at_ms)


async def test_everybody_in_the_unit_sees_a_saved_place_until_it_is_removed(world: World) -> None:
    status, body = await world.do("ada", save(note="the wall with the blue holds"))
    assert (status, body["outcome"]) == (200, "complete")
    place = body["payload"]["subject"]

    seen = {}
    for person in ("ada", "ben", "cleo"):  # cleo shares her location with neither
        _, read = await world.get(person, f"/v1/presence/places/{place}")
        seen[person] = read["payload"]
    assert seen["ada"].pop("revision") == 1
    assert seen["ben"].pop("revision") is None
    assert seen["ben"].pop("saved_at") == seen["ada"].pop("saved_at") is not None
    assert seen["ben"] == seen["ada"] == {
        "id": place, "name": "Climbing hall", "kind": "saved", "people": [], "unit": UNIT,
        "unit_primary": True,
        "room": None, "coordinate": {"latitude": 22.31, "longitude": 114.17}, "radius_m": 75.0,
        "note": "the wall with the blue holds", "saved_by": {"id": "ada", "name": "Ada"}}
    assert {**seen["cleo"], "saved_at": 0} == {**seen["ben"], "saved_at": 0, "revision": None}

    _, renamed = await world.do("ada", alter("rename_place", place, 1, name="The wall"))
    assert renamed["outcome"] == "complete"
    _, after = await world.get("ben", f"/v1/presence/places/{place}")
    assert (after["payload"]["name"], after["payload"]["note"]) == (
        "The wall", "the wall with the blue holds")
    _, removed = await world.do("ada", alter(
        "remove_place", place, renamed["payload"]["revision"]))
    assert (removed["outcome"], removed["payload"]["revision"]) == ("complete", None)
    assert await world.names("ben") == []


async def test_nobody_outside_the_unit_learns_of_a_place(world: World) -> None:
    place = await world.saved()
    assert await world.names("dan") == []
    assert said(await world.get("dan", f"/v1/presence/places/{place['subject']}")) == said(
        await world.get("dan", f"/v1/presence/places/{GONE}"))
    for kind, more in (("rename_place", {"name": "Mine"}), ("remove_place", {})):
        real = await world.do("dan", alter(kind, place["subject"], 1, **more))
        assert said(real) == said(await world.do("dan", alter(kind, GONE, 1, **more)))
        assert real[1]["payload"]["reason"] == "no_such_place"
    # Neither the name taken there nor the unit itself is told of.
    unknown = said(await world.do("dan", save(unit="never-there")))
    assert unknown[1]["payload"]["reason"] == "no_such_unit"
    assert said(await world.do("dan", save())) == unknown
    assert await world.names("ada") == ["Climbing hall"]


async def test_that_somebody_lives_at_a_place_never_shows_to_who_does_not_share_with_them(
    world: World,
) -> None:
    """ben lives where the provider's Home is, and somebody saved a place at the same spot. ada
    shares with ben and cleo, of the same unit, does not: she knows the place and not whose."""
    at = {"latitude": 22.3, "longitude": 114.2}
    await world.saved(name="Corner house", coordinate=at)
    await world.provider_lists(provided("Home", "p-home"))
    _, before = await world.get("cleo", "/v1/presence/places")
    await _learn_home(world, "ben", "p-home")
    await _shares(world, "ben", "live", 1)

    _, after = await world.get("cleo", "/v1/presence/places")
    assert (after["outcome"], after["from"], after["payload"]) == (
        before["outcome"], before["from"], before["payload"])
    known = {item["name"]: item for item in after["payload"]["items"]}
    assert {(item["kind"], len(item["people"])) for item in known.values()} == {("saved", 0)}
    corner = known["Corner house"]

    _, told = await world.get("ada", "/v1/presence/places")
    items = {item["name"]: item for item in told["payload"]["items"]}
    assert (items["Home"]["kind"], items["Home"]["people"]) == (
        "home", [{"id": "ben", "name": "Ben"}])
    # The saved place says the same to who may know: nothing of who lives there.
    assert {**items["Corner house"], "revision": None} == corner

    # Nor by trying: whose Home it is, or that there is one, no operation says to anybody.
    for kind, more in (("rename_place", {"name": "Mine"}), ("remove_place", {})):
        real = await world.do("cleo", alter(kind, items["Home"]["id"], 1, **more))
        assert said(real) == said(await world.do("cleo", alter(kind, GONE, 1, **more)))
    assert (await world.do("cleo", save(name="Home")))[1]["outcome"] == "complete"


async def test_a_room_with_several_ids_is_told_under_the_one_it_is_listed_by(
    world: World,
) -> None:
    former = ("signal", "room-1-before")
    world.rooms, world.units = {former: world.rooms[ROOM]}, {former: UNIT}
    for person in ("ada", "ben"):
        await world.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, scope_id(*former)), member=True,
            source="authored")
    await world.provider_lists(provided("Library", "p-1"))
    _, listed = await world.get("ada", "/v1/presence/places")
    assert [item["room"]["id"] for item in listed["payload"]["items"]] == [handle(ROOM)]


async def test_a_room_open_to_anybody_never_stands_for_a_circle(world: World) -> None:
    """Whom it lets in may know its words, and hears nothing there of where somebody is."""
    world.rooms[SECOND] = {None, "ada", "ben", "cleo"}  # type: ignore[arg-type]
    for person, room, member in (("ada", SECOND, True), ("ben", SECOND, True),
                                 ("ben", ROOM, False)):
        await world.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, scope_id(*room)), member=member,
            source="authored")
    await world.provider_lists(provided("Library", "p-1"))
    assert "signal:room-2" in (await world.pages("ada", UNIT))[UNIT].rooms
    _, listed = await world.get("ada", "/v1/presence/places")
    assert [item["room"]["id"] for item in listed["payload"]["items"]] == [handle(ROOM)]


async def test_a_provider_place_is_of_the_unit_and_nobodys_to_change(world: World) -> None:
    await world.provider_lists(provided("Library", "p-1"))
    assert [await world.names(p) for p in PEOPLE] == [["Library"]] * 3 + [[]]
    _, listed = await world.get("ada", "/v1/presence/places")
    (library,) = listed["payload"]["items"]
    assert library["room"] == {"id": handle(ROOM), "name": "Family"}
    assert [library[key] for key in ("unit", "note", "saved_by", "saved_at", "revision")] == [
        None] * 5
    for body in (alter("rename_place", library["id"], 1, name="Mine"),
                 alter("remove_place", library["id"], 1)):
        _, answer = await world.do("ada", body)
        assert (answer["outcome"], answer["payload"]["reason"]) == ("rejected", "no_such_place")


def _leave_the_circle(world: World) -> None:
    world.circles[CIRCLE].discard("ada")


def _lose_the_room(world: World) -> None:
    world.rooms[ROOM].discard("ada")


def _switch_location_off(world: World) -> None:
    world.units[ROOM] = None


async def test_a_provider_place_is_told_to_nora_only_in_a_unit_its_circle_is_shared_in(
    world: World,
) -> None:
    await world.provider_lists(provided("Pier", "p-pier"))
    ref = AboutReference("place", place_handle(CIRCLE, "p-pier"))
    for primary, told in ((UNIT, AskedAbout(text="Pier")), (ELSEWHERE, None)):
        owner = asked_about(world.places.reads, primary_unit=partial(str, primary),
                            screen=lambda _: None)
        assert await owner.names("ada", frozenset({ref})) == {ref: "Pier"}
        assert await owner.read("ada", "ada", ref) == told


def _leave_the_circle_where_location_is_off(world: World) -> None:
    _leave_the_circle(world)
    _switch_location_off(world)


BOTH = ["Climbing hall", "Library"]


@pytest.mark.parametrize(("lose", "left"), [
    (_leave_the_circle, BOTH),  # It is a place of her unit, where location is on.
    (_switch_location_off, BOTH),  # The places of her own circle are always hers to hear.
    (_leave_the_circle_where_location_is_off, BOTH[:1]),
    (_lose_the_room, []),
])
@pytest.mark.parametrize("during", [False, True])
async def test_a_place_goes_with_what_opened_it_even_during_the_read(
    world: World, lose: Callable[[World], None], left: list[str], during: bool,
) -> None:
    await world.provider_lists(provided("Library", "p-1"))
    await world.saved()
    before = await world.places.audience.reach("ada")
    if during:
        world.between = lambda: lose(world)
    else:
        lose(world)
    assert await world.names("ada") == left
    after = await world.places.audience.reach("ada")
    assert before is not None and after is not None and after.lost_since(before)


async def test_a_unit_place_goes_with_the_unit_even_during_the_read(world: World) -> None:
    place = await world.saved()
    before = await world.places.audience.reach("cleo")
    of_units = world.places.reads._store.of_units

    async def left_meanwhile(units: frozenset[str]) -> Any:
        rows = await of_units(units)
        world.rooms[ROOM].discard("cleo")
        return rows

    world.places.reads._store.of_units = left_meanwhile  # type: ignore[method-assign]
    assert await world.names("cleo") == []
    _, item = await world.get("cleo", f"/v1/presence/places/{place['subject']}")
    assert item["outcome"] == "nothing_found"
    after = await world.places.audience.reach("cleo")
    assert before is not None and after is not None and after.lost_since(before)


async def test_circles_that_cannot_be_read_are_unavailable_and_end_no_stream(
    world: World, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.provider_lists(provided("Library", "p-1"))
    before = await world.places.audience.reach("ada")
    world.unreadable = True
    for path in ("/v1/presence/places", f"/v1/presence/places/{GONE}"):
        status, body = await world.get("ada", path)
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
    caplog.clear()
    after = await world.places.audience.reach("ada")
    assert after is not None and before is not None and after.lost_since(before)
    assert caplog.records == []  # a look every ten seconds says it once nowhere
    _, unknown = await world.do("ada", alter("remove_place", GONE, 1))
    assert unknown["payload"]["reason"] == "no_such_place"  # no operation asks for a circle
    # Whether location is on or not: the places of her own circle would be hers to hear.
    world.units[ROOM] = None
    assert (await world.get("ada", "/v1/presence/places"))[0] == 503


async def test_access_gained_during_a_read_makes_it_unavailable_not_short(world: World) -> None:
    await world.provider_lists(provided("Library", "p-1"))
    world.rooms[ROOM].discard("cleo")
    world.between = lambda: world.rooms[ROOM].add("cleo")
    status, body = await world.get("cleo", "/v1/presence/places")
    assert (status, body["outcome"]) == (503, "unavailable")


async def test_one_operation_saves_once_and_its_identity_takes_no_other_effect(
    world: World,
) -> None:
    body = save()
    answers = await asyncio.gather(*(world.do("ada", body) for _ in range(4)))
    assert {a[1]["outcome"] for a in answers} == {"complete"}
    assert len({a[1]["payload"]["subject"] for a in answers}) == 1
    assert await world.names("ada") == ["Climbing hall"]

    _, other = await world.do("ada", {**body, "name": "Elsewhere"})
    assert (other["outcome"], other["payload"]["reason"]) == ("rejected", "operation_conflict")
    assert await world.names("ada") == ["Climbing hall"]

    path = f"/v1/intake/operations/{body['id']}"
    assert (await world.get("ada", path))[1]["payload"] == answers[0][1]["payload"]
    assert (await world.get("ben", path))[1]["outcome"] == "nothing_found"


async def test_only_who_saved_a_place_changes_it_and_only_as_they_saw_it(world: World) -> None:
    place = await world.saved()
    for body in (alter("rename_place", place["subject"], 1, name="Mine"),
                 alter("remove_place", place["subject"], 1)):
        _, answer = await world.do("ben", body)
        assert (answer["outcome"], answer["payload"]["reason"]) == ("denied", "not_yours")
        assert answer["payload"]["revision"] is None
    _, stale = await world.do("ada", alter("remove_place", place["subject"], 2))
    assert (stale["outcome"], stale["payload"]["reason"]) == ("rejected", "stale_revision")
    assert stale["payload"]["revision"] == 1
    assert await world.names("ben") == ["Climbing hall"]


async def _leave_the_unit(world: World) -> None:
    world.members[UNIT].discard("ada")


async def _suspended(world: World) -> None:
    held = world.bindings.people["ada"]
    world.bindings.people["ada"] = replace(held, lifecycle=PersonLifecycle.SUSPENDED)


@pytest.mark.parametrize("go", [_leave_the_unit, _suspended])
async def test_anybody_in_the_unit_may_remove_the_place_of_who_left_it_and_nobody_rename_it(
    world: World, go: Callable[[World], Any],
) -> None:
    place = await world.saved()
    await go(world)
    _, seen = await world.get("ben", f"/v1/presence/places/{place['subject']}")
    assert (seen["payload"]["saved_by"], seen["payload"]["revision"]) == (None, 1)
    _, renamed = await world.do("ben", alter("rename_place", place["subject"], 1, name="Mine"))
    assert (renamed["outcome"], renamed["payload"]["reason"]) == ("denied", "not_yours")
    _, outside = await world.do("dan", alter("remove_place", place["subject"], 1))
    assert outside["payload"]["reason"] == "no_such_place"
    _, removed = await world.do("ben", alter("remove_place", place["subject"], 1))
    assert removed["outcome"] == "complete"
    assert await world.names("cleo") == []


async def test_a_name_somebody_of_the_unit_already_gave_is_refused_as_nora_would_mix_them_up(
    world: World,
) -> None:
    await world.saved(name="Studio")
    _, taken = await world.do("ben", save(name="sTUDIO"))
    assert (taken["outcome"], taken["payload"]["reason"]) == ("rejected", "name_taken")
    assert taken["payload"]["subject"] is None
    other = await world.saved("ben", "Gym")
    _, renamed = await world.do("ben", alter(
        "rename_place", other["subject"], 1, name="STUDIO"))
    assert (renamed["payload"]["reason"], renamed["payload"]["revision"]) == ("name_taken", 1)
    assert await world.names("cleo") == ["Gym", "Studio"]
    # The same place may be written another way, and another unit has its own names.
    assert (await world.do("ben", alter(
        "rename_place", other["subject"], 1, name="GYM")))[1]["outcome"] == "complete"
    assert (await world.do("dan", save(name="Studio", unit=ELSEWHERE)))[1][
        "outcome"] == "complete"


async def test_of_two_people_who_give_one_name_at_once_one_is_refused(world: World) -> None:
    answers = await asyncio.gather(*(
        world.do(person, save(name="Studio")) for person in ("ada", "ben", "cleo")))
    assert sorted(str(body["payload"]["reason"]) for _, body in answers) == [
        "None", "name_taken", "name_taken"]
    assert await world.names("ada") == ["Studio"]


async def test_of_two_changes_to_what_was_seen_one_applies_and_the_other_is_stale(
    world: World,
) -> None:
    place = await world.saved()
    answers = await asyncio.gather(*(
        world.do("ada", alter("rename_place", place["subject"], place["revision"], name=name))
        for name in ("One", "Two", "Three")))
    ended = {name: body["payload"]["reason"]
             for name, (_, body) in zip(("One", "Two", "Three"), answers, strict=True)}
    applied = [name for name, reason in ended.items() if reason is None]
    assert len(applied) == 1
    assert sorted(filter(None, ended.values())) == ["stale_revision", "stale_revision"]
    assert await world.names("ada") == applied


async def test_a_home_names_only_who_lives_there_and_shares_with_the_viewer_now(
    world: World,
) -> None:
    await world.provider_lists(provided("Home", "p-home"))

    async def shown() -> tuple[str, list[str]]:
        _, body = await world.get("ada", "/v1/presence/places")
        (item,) = body["payload"]["items"]
        return item["kind"], [person["id"] for person in item["people"]]

    assert await shown() == ("saved", [])
    await _learn_home(world, "ben", "p-home")
    assert await shown() == ("saved", [])  # whether ben shares was never recorded
    await _shares(world, "ben", "live", 1)
    assert await shown() == ("home", ["ben"])
    await _shares(world, "ben", "sharing_off", 2)
    assert await shown() == ("saved", [])
    await _shares(world, "ben", "live", 3)
    before = await world.places.audience.reach("ada")
    world.between = lambda: world.circles[CIRCLE].discard("ben")
    assert await shown() == ("saved", [])  # he left the circle while it was read
    world.between = None
    assert await shown() == ("saved", [])
    after = await world.places.audience.reach("ada")
    assert before is not None and after is not None and after.lost_since(before)


async def test_somebody_who_comes_into_a_circle_while_it_is_read_is_not_left_out_silently(
    world: World,
) -> None:
    await world.provider_lists(provided("Home", "p-home"))
    await _learn_home(world, "ben", "p-home")
    await _shares(world, "ben", "live", 1)
    world.circles[CIRCLE].discard("ben")
    world.between = lambda: world.circles[CIRCLE].add("ben")
    status, body = await world.get("ada", "/v1/presence/places")
    assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
    _, body = await world.get("ada", "/v1/presence/places")
    (item,) = body["payload"]["items"]
    assert (item["kind"], [person["id"] for person in item["people"]]) == ("home", ["ben"])


async def test_whose_home_a_place_is_is_asked_once_for_everybody(world: World) -> None:
    await world.provider_lists(provided("Home", "p-home"), provided("Flat", "p-flat"))
    for person, place in (("ada", "p-flat"), ("ben", "p-home")):
        await _learn_home(world, person, place)
        await _shares(world, person, "live", 1)
    asked: list[str] = []

    def _statement(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    sa.event.listen(world.engine.sync_engine, "before_cursor_execute", _statement)
    _, body = await world.get("ada", "/v1/presence/places")
    lives = {item["name"]: [person["id"] for person in item["people"]]
             for item in body["payload"]["items"]}
    assert lives == {"Home": ["ben"], "Flat": ["ada"]}
    assert sum("FROM presence_derived_places" in statement for statement in asked) == 1


async def test_a_home_is_told_over_every_copy_the_viewer_may_see(world: World) -> None:
    """The circle is held by two units, and the home was learned in the second."""
    scopes = frozenset({(CIRCLE, UNIT), (CIRCLE, "zz-unit")})
    world.rooms[SECOND] = {"ada", "ben"}
    world.units[SECOND] = "zz-unit"
    for person in ("ada", "ben"):
        await world.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, scope_id(*SECOND)), member=True,
            source="authored")
    store = world.places.reads._store
    copies = tuple(ProvidedPlace(CIRCLE, unit, "p-home", "Home", 22.3, 114.2, 100.0)
                   for _, unit in sorted(scopes))

    async def provided_copies(asked: frozenset[tuple[str, str]]) -> Any:
        assert scopes <= asked
        return copies

    async def homes_of(_residents: Any) -> Any:
        return {((CIRCLE, "zz-unit"), "p-home"): frozenset({"ben"})}

    store.provided, store.homes_of = provided_copies, homes_of  # type: ignore[method-assign]
    _, body = await world.get("ada", "/v1/presence/places")
    (item,) = body["payload"]["items"]
    assert (item["kind"], [person["id"] for person in item["people"]]) == ("home", ["ben"])


async def test_a_place_says_whether_any_unit_that_holds_it_is_the_primary_one(
    world: World,
) -> None:
    """As Nora decides it: the provider's place is held by two units, a saved one by its own."""
    world.rooms[SECOND], world.units[SECOND] = {"ada", "ben"}, "a-unit"
    world.members["a-unit"] = {"ada"}
    for person in ("ada", "ben"):
        await world.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, scope_id(*SECOND)), member=True,
            source="authored")
    await world.saved()
    await world.saved(name="Elsewhere", unit="a-unit")
    copies = tuple(ProvidedPlace(CIRCLE, unit, "p-pier", "Pier", 22.3, 114.2, 100.0)
                   for unit in ("a-unit", UNIT))

    async def provided_copies(_asked: Any) -> Any:
        return copies

    world.places.reads._store.provided = provided_copies  # type: ignore[method-assign]
    _, body = await world.get("ada", "/v1/presence/places")
    told = {item["name"]: item["unit_primary"] for item in body["payload"]["items"]}
    assert told == {"Pier": True, "Climbing hall": True, "Elsewhere": False}
    copies = copies[:1]
    _, body = await world.get("ada", "/v1/presence/places")
    told = {item["name"]: item["unit_primary"] for item in body["payload"]["items"]}
    assert told == {"Pier": False, "Climbing hall": True, "Elsewhere": False}


async def test_a_place_a_person_saves_is_none_of_the_provider_s(world: World) -> None:
    """It takes no stay and no snapshot removes it."""
    await world.provider_lists(provided("Library", "p-1"))
    await world.saved()
    await world.provider_lists()
    assert await world.names("ada") == ["Climbing hall"]
    assert await SqlMobilityStore(world.engine).tagged_places() == []


async def test_a_snapshot_that_cannot_be_compared_is_written_and_told_all_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unread(**_asked: Any) -> list[SavedPlace]:
        raise RuntimeError("unread")

    with monkeypatch.context() as during:
        during.setattr(world.store, "places_for", unread)
        await world.provider_lists(provided("Library", "p-1"))
    assert await world.names("ada") == ["Library"]


async def test_the_list_is_paged_by_id_without_loss(world: World) -> None:
    for number in range(5):
        await world.saved(name=f"Place {number}")
    seen, cursor = [], ""
    while True:
        _, body = await world.get("ada", f"/v1/presence/places?limit=2{cursor}")
        page = body["payload"]
        assert page["complete"] and len(page["items"]) <= 2
        seen += [item["id"] for item in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&cursor={page['next_cursor']}"
    assert seen == sorted(seen) and len(set(seen)) == 5


@pytest.mark.parametrize("wrong", [
    {"name": "two\nlines"}, {"name": " "}, {"name": "x" * 81}, {"note": "a\x00b"},
    {"name": "Ho\u200bme"}, {"name": "Home\u202e"}, {"note": "\u2066a"}, {"unit": "u" * 129},
    {"coordinate": {"latitude": 91.0, "longitude": 0.0}}, {"radius_m": 5000.0},
    {"saved_by": "ben"},
])
async def test_a_malformed_place_is_a_bad_request(world: World, wrong: dict[str, Any]) -> None:
    assert (await world.do("ada", {**save(), **wrong}))[0] == 400
    assert await world.names("ada") == []


async def test_a_change_to_a_place_is_told_to_who_sees_it_and_only_when_there_is_one(
    world: World, clean_pg_url: str,
) -> None:
    heard: list[str] = []
    listener = await connect_listener(listen_dsn(clean_pg_url), "test-places")
    await listener.add_listener(CHANGES_CHANNEL, lambda *args: heard.append(args[-1]))

    async def told(act: Any) -> list[str]:
        heard.clear()
        await act
        await listener.execute("SELECT 1")  # what was sent before it has arrived with it
        changes = [decode_change(payload) for payload in heard]
        seen = []
        for person in PEOPLE:
            view = await world.places.audience.reach(person)
            assert view is not None
            if any(change is not None and view.sees(change) for change in changes):
                seen.append(person)
        return seen

    try:
        library = provided("Library", "p-1")
        assert await told(world.saved()) == ["ada", "ben", "cleo"]
        assert await told(world.provider_lists(library)) == ["ada", "ben", "cleo"]
        assert await told(world.provider_lists(library)) == []
        assert await told(world.provider_lists()) == ["ada", "ben", "cleo"]
        assert await told(world.do("ben", save())) == []  # the name is taken
    finally:
        await listener.close()


async def test_an_mcp_client_saves_a_place_and_hears_no_place_of_anybodys(
    world: World, aiohttp_client: Any,
) -> None:
    client = await outside(
        aiohttp_client, "ada",
        routes=(places_route(world.places.reads, lambda _p, _r: "Family", _primary, lambda: UNIT),),
        operations=(place_operations_route(world.places.operations),),
        kinds=("intake.save_place", "intake.rename_place", "intake.remove_place"))
    ask = save()
    status, body = await client.submit("intake", "save_place", **{
        key: value for key, value in ask.items() if key not in ("id", "kind")})
    assert (status, body["outcome"]) == (200, "complete"), body
    assert "22.31" not in str(body) and "Climbing hall" not in str(body)
    place, revision = body["payload"]["subject"], body["payload"]["revision"]
    assert await world.names("ada") == ["Climbing hall"]
    assert (await client.get("/v1/presence/places"))[0] == 404
    assert (await client.get(f"/v1/presence/places/{place}"))[0] == 404
    _, body = await client.submit(
        "intake", "rename_place", subject=place, revision=revision, name="Wall")
    assert body["outcome"] == "complete", body
    _, body = await client.submit("intake", "remove_place", subject=place,
                                  revision=body["payload"]["revision"])
    assert (body["outcome"], await world.names("ada")) == ("complete", [])
