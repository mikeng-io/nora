"""Saved places over a real database: the door's reads and operations, the collector's own store
beside them, and Nora's place resolution. A test changes who is in which room and circle."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.agent.room import RoomView
from nora.agent.whereis import Circle, resolvable_places
from nora.domain.api import Caller, CallerKind
from nora.domain.changes import decode_change
from nora.domain.identity import Identifier, room_handle
from nora.domain.lineage import room_key
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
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
from nora.location import place_operations_route, places_route
from nora.location.wire import DoorPlaces, door_places
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.managed import FakeBindingStore
from nora.web.v1 import build_door
from tests.infra.test_item_registration import _FixedRevisions

UNIT = "family"
ROOM = ("signal", "room-1")
SECOND = ("signal", "room-2")
CIRCLE, OTHER = "circle-1", "circle-2"
PEOPLE = ("ada", "ben", "cleo", "dan")
GONE = "place:0123456789ab"


def handle(room: tuple[str, str]) -> str:
    return room_handle(room_key(*room))


@dataclass
class World:
    """ada and ben share a circle and a room; cleo is in the room with a circle of her own; dan is
    in neither."""

    engine: Any
    store: PresenceStore
    bindings: FakeBindingStore
    circles: dict[str, set[str]]
    rooms: dict[tuple[str, str], set[str]]
    units: dict[tuple[str, str], str | None]
    between: Callable[[], None] | None = None
    unreadable: bool = False
    asked: int = 0
    places: DoorPlaces = field(init=False)
    client: Any = None

    async def named_rooms(self, person: str) -> frozenset[tuple[str, str]]:
        self.asked += 1  # an access question begins with the rooms; a read asks a second time
        if self.asked == 2 and self.between is not None:
            self.between()
        return frozenset(room for room, people in self.rooms.items() if person in people)

    async def current_circles(self) -> Mapping[str, frozenset[str]]:
        if self.unreadable:
            raise RuntimeError("circles are unavailable")
        return {circle: frozenset(people) for circle, people in self.circles.items()}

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

    async def saved(self, person: str = "ada", name: str = "Climbing hall") -> dict[str, Any]:
        _, body = await self.do(person, save(name))
        assert body["outcome"] == "complete", body
        return body["payload"]

    async def nora_finds(self) -> list[str]:
        """The names Nora's tools resolve a place among, in the room."""

        class _Room:
            async def scope(self) -> RoomView:
                return RoomView(True, (PersonRef("ada", "Ada"), PersonRef("ben", "Ben")))

        found = await resolvable_places(
            room=_Room(), circles=(Circle(CIRCLE, frozenset(self.circles[CIRCLE])),),
            presence=self.store, unit=UNIT)
        assert found is not None
        return [place.name for place in found]

    async def provider_lists(self, *places: SavedPlace, circle: str = CIRCLE) -> None:
        """The collector's hourly snapshot of a circle."""
        await self.store.replace_places(circle_id=circle, places=list(places),
                                        observed_persons=sorted(self.circles[circle]))


def provided(name: str, place_id: str, circle: str = CIRCLE) -> SavedPlace:
    return SavedPlace(circle_id=circle, place_id=place_id, name=name, lat=22.3, lng=114.2,
                      radius_m=100.0, updated_ms=1_795_000_000_000)


def save(name: str = "Climbing hall", room: tuple[str, str] = ROOM, **more: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": "save_place", "room": handle(room), "name": name,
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
        rooms={ROOM: {"ada", "ben", "cleo"}}, units={ROOM: UNIT, SECOND: UNIT})
    made.places = door_places(
        engine, registration=registration, positions=made.store, bindings=bindings,
        named_rooms=made.named_rooms, current_circles=made.current_circles,
        location_unit=lambda platform, room: made.units.get((platform, room)))
    app: web.Application = build_door(
        routes=(places_route(made.places.reads, lambda _p, _r: "Family"),), identify=_identify,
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


async def _shares(world: World, person: str, state: str, at_ms: int) -> None:
    await world.store.record_member_state(
        circle_id=CIRCLE, person_id=person, state=state, at_ms=at_ms)


async def test_a_saved_place_is_shown_to_its_circle_and_found_by_nora_until_it_is_removed(
    world: World,
) -> None:
    status, body = await world.do("ada", save(note="the wall with the blue holds"))
    assert (status, body["outcome"]) == (200, "complete")
    place = body["payload"]["subject"]

    _, seen = await world.get("ben", f"/v1/presence/places/{place}")
    item = seen["payload"]
    assert item.pop("saved_at") is not None
    assert item == {
        "id": place, "name": "Climbing hall", "kind": "saved", "people": [],
        "room": {"id": handle(ROOM), "name": "Family"},
        "coordinate": {"latitude": 22.31, "longitude": 114.17}, "radius_m": 75.0,
        "note": "the wall with the blue holds", "saved_by": {"id": "ada", "name": "Ada"},
        "revision": None}
    assert await world.nora_finds() == ["Climbing hall"]

    await world.provider_lists(provided("Library", "p-1"))
    assert await world.names("ada") == ["Climbing hall", "Library"]

    _, own = await world.get("ada", f"/v1/presence/places/{place}")
    _, renamed = await world.do("ada", alter(
        "rename_place", place, own["payload"]["revision"], name="The wall"))
    assert renamed["outcome"] == "complete"
    assert await world.nora_finds() == ["Library", "The wall"]
    _, after = await world.get("ben", f"/v1/presence/places/{place}")
    assert after["payload"]["note"] == "the wall with the blue holds"

    _, removed = await world.do("ada", alter(
        "remove_place", place, renamed["payload"]["revision"]))
    assert removed["outcome"] == "complete"
    assert await world.names("ben") == ["Library"]
    assert await world.nora_finds() == ["Library"]


@pytest.mark.parametrize("person", ["cleo", "dan"])
async def test_somebody_outside_the_circle_learns_nothing_of_a_place(
    world: World, person: str,
) -> None:
    place = await world.saved()
    assert await world.names("ada") == ["Climbing hall"]
    assert await world.names(person) == []
    assert said(await world.get(person, f"/v1/presence/places/{place['subject']}")) == said(
        await world.get(person, f"/v1/presence/places/{GONE}"))
    for kind, more in (("rename_place", {"name": "Mine"}), ("remove_place", {})):
        real = await world.do(person, alter(kind, place["subject"], place["revision"], **more))
        assert said(real) == said(await world.do(
            person, alter(kind, GONE, place["revision"], **more)))
        assert real[1]["payload"]["reason"] == "no_such_place"
    assert await world.names("ada") == ["Climbing hall"]


async def test_a_room_that_shares_no_location_with_the_caller_is_no_room_to_save_into(
    world: World,
) -> None:
    unknown = said(await world.do("dan", save(room=("signal", "never-there"))))
    assert unknown[1]["payload"]["reason"] == "no_such_room"
    assert said(await world.do("dan", save())) == unknown
    world.units[ROOM] = None
    assert said(await world.do("ada", save())) == unknown
    world.units[ROOM] = UNIT
    assert (await world.do("ada", save()))[1]["outcome"] == "complete"


def _leave_the_circle(world: World) -> None:
    world.circles[CIRCLE].discard("ada")


def _lose_the_room(world: World) -> None:
    world.rooms[ROOM].discard("ada")


def _switch_location_off(world: World) -> None:
    world.units[ROOM] = None


@pytest.mark.parametrize("lose", [_leave_the_circle, _lose_the_room, _switch_location_off])
@pytest.mark.parametrize("during", [False, True])
async def test_a_place_goes_with_the_access_to_its_circle_even_during_the_read(
    world: World, lose: Callable[[World], None], during: bool,
) -> None:
    place = await world.saved()
    before = await world.places.audience.reach("ada")
    if during:
        world.between = lambda: lose(world)
    else:
        lose(world)
    _, item = await world.get("ada", f"/v1/presence/places/{place['subject']}")
    assert item["outcome"] == "nothing_found"
    world.between = None
    assert await world.names("ada") == []
    _, tried = await world.do("ada", alter("remove_place", place["subject"], place["revision"]))
    assert tried["payload"]["reason"] == "no_such_place"
    after = await world.places.audience.reach("ada")
    assert before is not None and after is not None
    assert after.lost_since(before)


async def test_circles_that_cannot_be_read_are_unavailable_and_end_no_stream(
    world: World,
) -> None:
    await world.saved()
    before = await world.places.audience.reach("ada")
    world.unreadable = True
    for path in ("/v1/presence/places", f"/v1/presence/places/{GONE}"):
        status, body = await world.get("ada", path)
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
    status, body = await world.do("ada", save())
    assert (status, body["outcome"]) == (503, "unavailable")
    after = await world.places.audience.reach("ada")
    assert after is not None and before is not None and after.lost_since(before)


async def test_access_gained_during_a_read_makes_it_unavailable_not_short(world: World) -> None:
    await world.saved()
    await world.provider_lists(provided("Studio", "p-9", OTHER), circle=OTHER)
    world.between = lambda: world.circles[OTHER].add("ada")
    status, body = await world.get("ada", "/v1/presence/places")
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
    await world.provider_lists(provided("Library", "p-1"))
    _, listed = await world.get("ada", "/v1/presence/places")
    library = next(i for i in listed["payload"]["items"] if i["name"] == "Library")
    assert library["revision"] is None and library["saved_by"] is None

    for person, subject in (("ben", place["subject"]), ("ada", library["id"])):
        for body in (alter("rename_place", subject, place["revision"], name="Mine"),
                     alter("remove_place", subject, place["revision"])):
            _, answer = await world.do(person, body)
            assert (answer["outcome"], answer["payload"]["reason"]) == ("denied", "not_yours")
            assert answer["payload"]["revision"] is None
    _, stale = await world.do("ada", alter(
        "remove_place", place["subject"], place["revision"] - 1))
    assert (stale["outcome"], stale["payload"]["reason"]) == ("rejected", "stale_revision")
    assert stale["payload"]["revision"] == place["revision"]
    assert await world.names("ben") == ["Climbing hall", "Library"]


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
    world.between = lambda: world.circles[CIRCLE].discard("ben")
    assert await shown() == ("saved", [])  # he left the circle while it was read
    world.between = None
    assert await shown() == ("saved", [])


async def test_a_place_a_person_saves_takes_over_neither_a_stay_nor_a_known_name(
    world: World,
) -> None:
    await world.provider_lists(provided("Home", "p-home"))
    await world.saved(name="Home")
    await world.saved(name="A place")
    tags = await SqlMobilityStore(world.engine).tagged_places()
    assert [tag.place_id for tag in tags] == ["p-home"]
    # The provider's comes first, so its name is the one a lookup reaches.
    places = await world.store.places_for(circle_id=CIRCLE, unit=UNIT)
    assert [(p.name, p.saved_by) for p in places] == [
        ("Home", None), ("A place", "ada"), ("Home", "ada")]


async def test_a_room_that_stands_for_two_circles_alike_takes_no_place(world: World) -> None:
    world.circles[OTHER] = {"ada", "ben"}
    _, unclear = await world.do("ada", save())
    assert (unclear["outcome"], unclear["payload"]["reason"]) == ("rejected", "circle_unclear")
    world.circles[OTHER] = {"ada"}
    await world.saved()
    assert await world.names("ben") == ["Climbing hall"]


async def test_a_room_says_it_takes_a_place_only_when_saving_there_would_work(
    world: World,
) -> None:
    rooms = [ROOM, SECOND]

    async def takes(person: str) -> list[bool | None]:
        said = await world.places.reads.rooms_that_share(person, rooms)
        for room in rooms:
            if said[room] is not None:
                _, answer = await world.do(person, save(room=room))
                assert (answer["outcome"] == "complete") is said[room]
        return [said[room] for room in rooms]

    assert await takes("ada") == [True, False]  # she is not in the second room
    assert await takes("dan") == [False, False]
    world.circles[OTHER] = {"ada", "ben"}
    assert await takes("ada") == [False, False]  # which circle would see it is not clear
    world.circles[OTHER] = {"cleo"}
    world.units[SECOND], world.unreadable = None, True
    assert await takes("ada") == [None, False]
    world.units[ROOM] = None
    assert await takes("ada") == [False, False]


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
    {"coordinate": {"latitude": 91.0, "longitude": 0.0}}, {"radius_m": 5000.0},
    {"saved_by": "ben"},
])
async def test_a_malformed_place_is_a_bad_request(world: World, wrong: dict[str, Any]) -> None:
    assert (await world.do("ada", {**save(), **wrong}))[0] == 400
    assert await world.names("ada") == []


async def test_a_change_to_a_place_is_told_to_its_circle_alone_and_only_when_there_is_one(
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
        assert await told(world.saved()) == ["ada", "ben"]
        assert await told(world.provider_lists(library)) == ["ada", "ben"]
        assert await told(world.provider_lists(library)) == []
        assert await told(world.provider_lists()) == ["ada", "ben"]
        assert await told(world.do("ben", save(name="bad\nname"))) == []
    finally:
        await listener.close()
