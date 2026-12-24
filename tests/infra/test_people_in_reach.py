"""Whom somebody may see, over the real door routes and Postgres: the active people on the member
list of a room the caller may view now. Everybody else answers as somebody who was invented."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.api import Caller, CallerKind, OperationOutcome, encode_cursor
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier, room_handle
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    Operation,
    RosterSync,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.domain.resource_registry import Conversation, room_address
from nora.domain.rollup import room_key
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.obs.metrics import Metrics
from nora.people import (
    AuthorityService,
    DoorPeople,
    LookOperations,
    PeopleInReach,
    SqlPeopleInReach,
)
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.member_lists import SqlMemberLists
from nora.people.adapters.operations_api import ProfileOperation
from nora.people.domain.people_in_reach import Look
from nora.policy import Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

HIKERS, FLAT, CHESS, PLAZA = "conv-hikers", "conv-flat", "conv-chess", "conv-plaza"
HIKERS_MOVED = "conv-hikers-moved"
BRIDGE = Actor(ActorKind.SERVICE, service_id="generated-bridge", sources={"signal"})
VIEWER, VIEWER_TOKEN = "person-viewer", "synthetic-reach-token"
DIRECT = Scope(ScopeKind.ROOM, room_scope_id("portal", VIEWER))
HEADERS = {"Authorization": f"Bearer {VIEWER_TOKEN}"}
PEOPLE = "/v1/management/identities"
_VOLATILE = re.compile(r'"(when|trace)":\s*(?:"[^"]*"|null)')


def _room(conversation: str) -> Scope:
    return Scope(ScopeKind.ROOM, room_scope_id("signal", conversation))


def _members(conversation: str, platform: str = "signal") -> str:
    return f"/v1/management/rooms/{room_handle(room_key(platform, conversation))}/members"


def _in_room(conversation: str, platform: str = "signal") -> str:
    return f"{PEOPLE}?room={room_handle(room_key(platform, conversation))}"


def _view(who: Any, conversation: str) -> Statement:
    return Statement(who, Action.VIEW, room_address("signal", conversation), Effect.ALLOW,
                     authored())


class _Grants(FakeGrantStore):
    """Counts the questions put to the access store."""

    asked = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        self.asked += 1
        return await super().ask(questions, registry)


class _Reads(SqlPeopleInReach):
    """Lets something happen right after the member lists were read."""

    then: Any = None

    async def listed(self, viewer: str, rooms: Any) -> Any:
        found = await super().listed(viewer, rooms)
        if self.then is not None:
            then, self.then = self.then, None
            await then()
        return found


class _Topology(FakeTopologySource):
    """Lists the viewer's direct room among the rooms, as a source that keeps its list might."""

    async def scopes(self) -> tuple[Scope, ...]:
        return (*await super().scopes(), DIRECT)


@dataclass
class World:
    engine: AsyncEngine
    bindings: SqlBindingStore
    statements: FakeStatementRecord = field(default_factory=FakeStatementRecord)
    grants: _Grants = field(default_factory=_Grants)
    labels: dict[str, str] = field(default_factory=dict)
    topology: FakeTopologySource = field(default_factory=lambda: _Topology(
        rooms={_room(HIKERS).id: ("near", False), _room(FLAT).id: ("near", False),
               _room(PLAZA).id: ("near", False), _room(CHESS).id: ("far", False)},
        room_aliases={_room(HIKERS_MOVED).id: _room(HIKERS).id},
        units={"near": "home", "far": "home"}, workspaces={"home"}, primary_unit="near"))
    client: Any = None

    def __post_init__(self) -> None:
        self.authority = AuthorityService(
            self.bindings, self.statements, self.grants, self.topology)
        self.reads = _Reads(self.engine)
        self.reach = PeopleInReach(
            topology=self.topology, authority=self.authority, reads=self.reads,
            room_label=lambda _platform, room: self.labels.get(room, ""))
        self.looks = LookOperations(self.reads)

    async def door(self, aiohttp_client: Any) -> World:
        """The real door over this world, with the viewer signed in."""
        sessions, now = FakeSessionAuthority(), datetime.now(UTC)
        sessions.mint(VIEWER_TOKEN, PersonSession(
            session_id="sess-viewer", external_id=VIEWER, authenticated_at=now,
            expires_at=now + timedelta(hours=1), methods=("code",)))
        people = DoorPeople(self.reach, self.looks, {}, SqlMemberLists(self.engine))
        self.client = await aiohttp_client(build_public_door(
            routes=public_routes(
                bindings=self.bindings, sessions=sessions, topology=self.topology,
                authority=self.authority, room_label=lambda _p, _c: "", people=people),
            operations=public_operations(
                bindings=self.bindings, sessions=sessions, statements=self.statements,
                fresh_proof_seconds=300, people=people),
            metrics=Metrics(), bindings=self.bindings, sessions=sessions))
        return self

    async def person(self, person_id: str, name: str, *rooms: str) -> None:
        await self.bindings.register(
            person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=name),
            account=ManagedAccount(
                account_id=str(uuid4()), person_id=person_id, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"account-{person_id}")}),
                state=AccountState.BOUND))
        for room in rooms:
            await self.bindings.set_membership(
                person_id=person_id, scope=_room(room), member=True, source="generated-list")

    async def access(self, *, add: Any = (), release: Any = ()) -> None:
        out = await self.statements.change(add=add, release=release, operation_id=uuid4().hex)
        assert out.status is OutcomeStatus.COMPLETE
        assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE

    async def get(self, path: str) -> tuple[int, dict[str, Any]]:
        resp = await self.client.get(path, headers=HEADERS)
        return resp.status, await resp.json()

    async def alike(self, *paths: str) -> bool:
        """Whether every path answers *nothing found* with the same bytes."""
        answers = set()
        for path in paths:
            resp = await self.client.get(path, headers=HEADERS)
            body = await resp.text()
            assert json.loads(body)["outcome"] == "nothing_found", path
            answers.add((resp.status, _VOLATILE.sub("", body)))
        return len(answers) == 1

    async def names(self, path: str = PEOPLE) -> list[str]:
        _, body = await self.get(path)
        return [item["name"] for item in body["payload"]["items"]]


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    try:
        world = World(engine, SqlBindingStore(engine))
        await world.person(VIEWER, "Zoe", HIKERS, FLAT)
        await world.person("person-ada", "ada", HIKERS)
        await world.person("person-ben", "Ben", FLAT, HIKERS_MOVED)
        await world.person("person-far", "Farid", CHESS)
        await world.person("person-plaza", "Pia", PLAZA)
        await world.access(add=[
            _view(Identity(VIEWER), HIKERS), _view(Identity(VIEWER), FLAT),
            _view(Identity("person-far"), CHESS), _view(ANYONE, PLAZA)])
        await world.door(aiohttp_client)
        yield world
    finally:
        await engine.dispose()


async def test_the_caller_comes_first_and_then_whoever_shares_a_viewable_room_by_name(
    world: World,
) -> None:
    _, body = await world.get(PEOPLE)

    mine, *others = body["payload"]["items"]
    assert mine == {"id": VIEWER, "name": "Zoe", "self": True, "look": None,
                    "recognition": None, "social_reading": None}
    assert others == [
        {"id": "person-ada", "name": "ada", "self": False, "look": None},
        {"id": "person-ben", "name": "Ben", "self": False, "look": None}]
    assert body["payload"]["order"] == "self,name,id"
    assert body["payload"]["complete"] is True
    _, one = await world.get(f"{PEOPLE}/person-ada")
    assert one["payload"] == others[0]


async def test_a_rooms_people_are_named_under_every_id_the_room_carries(world: World) -> None:
    _, body = await world.get(_members(HIKERS))
    assert body["payload"]["items"] == [
        {"id": "person-ada", "name": "ada"}, {"id": "person-ben", "name": "Ben"},
        {"id": VIEWER, "name": "Zoe"}]


async def test_somebody_of_another_unit_suspended_merged_or_gone_answers_as_nobody(
    world: World,
) -> None:
    await world.person("person-held-back", "Sol", HIKERS)
    await world.person("person-before", "Ada before", HIKERS)
    await world.person("person-left", "Lea", HIKERS)
    assert {"Sol", "Ada before", "Lea"} <= set(await world.names())

    await world.bindings.set_lifecycle(
        person_id="person-held-back", lifecycle=PersonLifecycle.SUSPENDED)
    await world.bindings.consolidate(survivor="person-ada", former="person-before")
    await world.bindings.set_membership(
        person_id="person-left", scope=_room(HIKERS), member=False, source="generated-list")

    assert await world.names() == ["Zoe", "ada", "Ben"]
    assert await world.names(_members(HIKERS)) == ["ada", "Ben", "Zoe"]
    assert await world.alike(*(f"{PEOPLE}/{who}" for who in (
        "person-invented", "person-far", "person-held-back", "person-before", "person-left")))


async def test_a_room_not_viewed_a_direct_room_and_an_invented_one_answer_alike(
    world: World,
) -> None:
    for who in (VIEWER, "person-far"):
        await world.bindings.set_membership(
            person_id=who, scope=DIRECT, member=True, source="generated-list")
    assert "Farid" not in await world.names()
    assert await world.alike(
        _members("conv-invented"), _members(CHESS), _members(VIEWER, "portal"),
        "/v1/management/rooms/not-a-room/members")
    assert await world.alike(*(_in_room(*room) for room in (
        ("conv-invented",), (CHESS,), (VIEWER, "portal"))), f"{PEOPLE}?room=not-a-room")


async def test_a_room_lost_while_it_is_read_names_nobody(world: World) -> None:
    async def lose() -> None:
        await world.access(release=[_view(Identity(VIEWER), HIKERS)])

    async def gain() -> None:
        await world.access(add=[_view(Identity(VIEWER), HIKERS)])

    invented = f"{PEOPLE}/person-invented"
    world.reads.then = lose
    assert await world.names() == ["Zoe", "Ben"]
    for lost, same in ((f"{PEOPLE}/person-ada", invented),
                       (_members(HIKERS), _members("conv-invented"))):
        await gain()
        world.reads.then = lose
        assert await world.alike(lost, same)


async def test_a_room_open_to_anyone_names_its_people_only_to_whoever_is_on_its_list(
    world: World,
) -> None:
    assert await world.alike(f"{PEOPLE}/person-plaza", f"{PEOPLE}/person-invented")
    assert await world.alike(_members(PLAZA), _members("conv-invented"))

    await world.bindings.set_membership(
        person_id=VIEWER, scope=_room(PLAZA), member=True, source="generated-list")

    assert await world.names() == ["Zoe", "ada", "Ben", "Pia"]
    assert await world.names(_members(PLAZA)) == ["Pia", "Zoe"]


async def test_pages_follow_each_other_and_a_cursor_tells_nothing_of_who_is_not_shown(
    world: World,
) -> None:
    for path, whole in ((PEOPLE, ["Zoe", "ada", "Ben"]), (_members(HIKERS), ["ada", "Ben", "Zoe"])):
        walked, cursor = [], ""
        while cursor is not None:
            _, body = await world.get(f"{path}?limit=1{cursor and '&cursor=' + cursor}")
            walked += [i["name"] for i in body["payload"]["items"]]
            assert len(body["payload"]["items"]) == 1
            last, cursor = cursor, body["payload"]["next_cursor"]
        assert walked == whole
        assert (await world.get(f"{_members(FLAT)}?cursor={last}"))[0] == 400  # another list's

    async def after(**place: Any) -> tuple[int, Any]:
        cursor = encode_cursor({"list": "identities", **place})
        status, body = await world.get(f"{PEOPLE}?cursor={cursor}")
        return status, body.get("payload")

    hidden, invented = [await after(after=who, place=1)
                        for who in ("person-far", "person-invented")]
    assert hidden == invented and hidden[0] == 200
    for place in ({}, {"place": -1}, {"place": True}, {"place": "1"}):
        assert (await after(after=VIEWER, **place))[0] == 400


async def test_whoever_was_shown_and_leaves_or_is_renamed_hides_nobody_who_follows(
    world: World,
) -> None:
    for person, name in (("person-cat", "Cat"), ("person-dan", "Dan")):
        await world.person(person, name, HIKERS)

    async def rest_after(change: Any) -> list[str]:
        """The page after the first three, `change` having happened in between."""
        _, first = await world.get(f"{PEOPLE}?limit=3")
        assert first["payload"]["items"][-1]["id"] == "person-ben"
        await change()
        return await world.names(f"{PEOPLE}?cursor={first['payload']['next_cursor']}")

    async def rename(name: str) -> None:
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(MANAGED_PERSON).values(display_name=name).where(
                MANAGED_PERSON.c.person_id == "person-ben"))

    async def leave() -> None:
        await world.bindings.set_lifecycle(
            person_id="person-ben", lifecycle=PersonLifecycle.SUSPENDED)

    async def renamed_last() -> None:
        await rename("Zed")

    async def nothing() -> None:
        return None

    assert await rest_after(nothing) == ["Cat", "Dan"]
    assert await rest_after(renamed_last) == ["Cat", "Dan", "Zed"]
    await rename("Ben")
    assert await rest_after(leave) == ["Cat", "Dan"]


async def test_the_people_of_one_room_come_with_their_looks_in_one_read(world: World) -> None:
    for who, look in (("person-ada", Look(shape="blob")), (VIEWER, Look(shape="bean"))):
        await world.looks.submit(_caller(who), operation_id=uuid4(), look=look)
    world.grants.asked = 0
    _, body = await world.get(_in_room(HIKERS))
    assert world.grants.asked == 2  # one question, and again before release
    assert [(i["name"], i["self"], i["look"] and i["look"]["shape"])
            for i in body["payload"]["items"]] == [
        ("Zoe", True, "bean"), ("ada", False, "blob"), ("Ben", False, None)]
    assert body["payload"]["complete"] is False  # no source ever listed this room whole

    _, first = await world.get(f"{_in_room(HIKERS)}&limit=2")
    cursor = first["payload"]["next_cursor"]
    assert await world.names(f"{_in_room(HIKERS)}&cursor={cursor}") == ["Ben"]
    assert (await world.get(f"{_in_room(FLAT)}&cursor={cursor}"))[0] == 400
    assert (await world.get(f"{PEOPLE}?cursor={cursor}"))[0] == 400
    assert (await world.get(f"{_members(HIKERS)}?cursor={cursor}"))[0] == 400  # the other list

    await world.bindings.set_membership(
        person_id=VIEWER, scope=_room(HIKERS), member=False, source="generated-list")
    assert await world.names(_in_room(HIKERS)) == ["ada", "Ben"]  # may view, and is not on it
    world.grants.down = True
    for room in (HIKERS, "conv-invented"):
        assert (await world.get(_in_room(room)))[0] == 503


async def test_a_rooms_people_are_found_by_the_id_the_rooms_list_gives_it(
    world: World, aiohttp_client: Any,
) -> None:
    """With the topology Nora runs on, whose room answers to a former id as well."""
    topology = FileTopologySource(Policy(conversations=(Conversation(
        platform="signal", ids=frozenset({HIKERS, HIKERS_MOVED}), primary_id=HIKERS,
        persons=None, unit="near"),)))
    world.topology = topology
    world.__post_init__()
    _, rooms = await (await world.door(aiohttp_client)).get("/v1/management/rooms")
    (room,) = rooms["payload"]["items"]
    assert await world.names(f"{PEOPLE}?room={room['id']}") == ["Zoe", "ada", "Ben"]
    assert await world.names(f"/v1/management/rooms/{room['id']}/members") == ["ada", "Ben", "Zoe"]


async def test_an_unfinished_identity_is_missing_and_said_to_be(world: World) -> None:
    await world.bindings.hold_identity(person_id="person-ada", operation_id="generated-link")

    _, listed = await world.get(PEOPLE)
    _, members = await world.get(_members(HIKERS))

    assert "person-ada" not in json.dumps([listed, members])
    assert listed["payload"]["complete"] is False and members["payload"]["complete"] is False
    assert (await world.get(f"{PEOPLE}/person-ada"))[0] == 503
    assert (await world.get("/v1/management/rooms?person=person-ada"))[0] == 503
    _, in_room = await world.get(_in_room(HIKERS))
    assert "person-ada" not in json.dumps(in_room) and in_room["payload"]["complete"] is False


async def test_when_access_cannot_be_asked_the_caller_is_given_alone_and_nobody_is_denied(
    world: World,
) -> None:
    await world.looks.submit(_caller(), operation_id=uuid4(), look=Look(shape="blob"))
    _, first = await world.get(f"{PEOPLE}?limit=1")
    world.grants.down = True

    status, body = await world.get(PEOPLE)

    assert status == 200 and [i["id"] for i in body["payload"]["items"]] == [VIEWER]
    assert body["payload"]["complete"] is False and "people.in_reach" in body["from"]["failed"]
    (mine,) = body["payload"]["items"]
    assert mine["look"]["shape"] == "blob"  # null would say that no look was ever chosen
    assert (await world.get(f"{PEOPLE}/{VIEWER}"))[1]["payload"] == mine
    for path in (f"{PEOPLE}/person-ada", f"{PEOPLE}/person-invented", _members(HIKERS),
                 _members("conv-invented"),
                 f"{PEOPLE}?cursor={first['payload']['next_cursor']}"):
        assert (await world.get(path))[0] == 503, path


async def test_access_is_asked_in_one_question_and_once_more_before_release(world: World) -> None:
    for path in (PEOPLE, _members(HIKERS)):
        world.grants.asked = 0
        await world.get(path)
        assert world.grants.asked == 2


async def test_a_first_page_of_one_is_the_caller_and_asks_access_nothing(world: World) -> None:
    await world.looks.submit(_caller(), operation_id=uuid4(), look=Look(shape="blob"))
    world.grants.asked = 0
    _, body = await world.get(f"{PEOPLE}?limit=1")
    _, item = await world.get(f"{PEOPLE}/{VIEWER}")
    assert world.grants.asked == 0
    (mine,) = body["payload"]["items"]
    assert mine == item["payload"] and mine["self"] is True and mine["look"]["shape"] == "blob"
    assert body["payload"]["complete"] is True
    assert await world.names(f"{PEOPLE}?cursor={body['payload']['next_cursor']}") == ["ada", "Ben"]


async def test_the_rooms_shared_with_somebody_are_those_where_they_are_seen(world: World) -> None:
    async def shared(person: str) -> list[str]:
        _, body = await world.get(f"/v1/management/rooms?person={person}")
        return [room["id"] for room in body["payload"]["items"]]

    hikers, flat = (room_handle(room_key("signal", room)) for room in (HIKERS, FLAT))
    assert await shared("person-ada") == [hikers]
    assert await shared("person-ben") == sorted([hikers, flat])
    rooms = "/v1/management/rooms?person="
    assert await world.alike(*(rooms + who for who in (
        "person-far", "person-plaza", "person-invented")))
    world.grants.down = True
    assert (await world.get(f"{rooms}person-ada"))[0] == 503


def _sync(observed_ms: int, *people: str, complete: bool = True) -> Operation:
    return Operation(
        operation_id=uuid4().hex, kind="sync_membership", actor=BRIDGE,
        target=Target(TargetKind.SCOPE, scope=_room(HIKERS)),
        payload=RosterSync(
            members=frozenset(Identifier("signal", "uuid", f"account-{p}") for p in people),
            complete=complete, collection=HIKERS, observed_ms=observed_ms),
        observed_revisions={"authority": "0"})


async def test_the_time_of_a_member_list_is_when_it_was_last_seen_whole(world: World) -> None:
    async def told() -> tuple[bool, datetime, list[str]]:
        _, body = await world.get(_members(HIKERS))
        return (body["payload"]["complete"], datetime.fromisoformat(body["when"]),
                [item["name"] for item in body["payload"]["items"]])

    seen = int(time.time() * 1000) - 60_000
    assert (await told())[0] is False  # no source ever listed this room

    whole = await world.authority.apply(_sync(seen, VIEWER, "person-far"))
    assert whole.status is OutcomeStatus.COMPLETE
    assert await told() == (
        True, datetime.fromtimestamp(seen / 1000, UTC), ["ada", "Ben", "Farid", "Zoe"])

    partial = await world.authority.apply(_sync(seen + 1000, VIEWER, complete=False))
    assert partial.status is OutcomeStatus.COMPLETE
    complete, when, names = await told()
    assert complete is False and when > datetime.fromtimestamp(seen / 1000 + 30, UTC)
    assert names == ["ada", "Ben", "Farid", "Zoe"]  # nobody left by a list seen in part


def _caller(person_id: str = VIEWER) -> Caller:
    return Caller(CallerKind.PERSON, person_id, "sess-1")


async def _profile(world: World, look: Any, op: UUID | None = None) -> tuple[int, Any]:
    resp = await world.client.post("/v1/management/operations", headers=HEADERS, json={
        "id": str(op or uuid4()), "kind": "profile", "look": look})
    return resp.status, await resp.json()


async def test_a_look_is_chosen_by_its_holder_and_read_by_whoever_sees_them(world: World) -> None:
    mine = {"hue": 101.5, "shape": "hexagon", "eyes": "wink", "mouth": None}
    op = uuid4()
    status, body = await _profile(world, mine, op)
    assert status == 200 and body["outcome"] == "complete"
    assert {name: said for name, said in body["payload"].items() if said is not None} == {
        "id": str(op), "kind": "profile", "outcome": "complete",
        "recorded_at": body["payload"]["recorded_at"]}
    assert (await world.get(f"/v1/management/operations/{op}"))[1]["payload"] == body["payload"]
    assert (await world.get(f"{PEOPLE}/{VIEWER}"))[1]["payload"]["look"] == mine

    answer = await world.looks.submit(
        _caller("person-ada"), operation_id=op, look=Look(shape="blob"))  # her own id space
    assert answer.outcome is OperationOutcome.COMPLETE
    assert (await world.get(f"{PEOPLE}/person-ada"))[1]["payload"]["look"] == {
        "hue": None, "shape": "blob", "eyes": None, "mouth": None}
    assert (await world.get(f"{PEOPLE}/{VIEWER}"))[1]["payload"]["look"] == mine


async def test_a_look_sent_again_never_puts_an_older_one_back(world: World) -> None:
    first = uuid4()
    for op, shape in ((first, "tall"), (uuid4(), "wide"), (first, "tall")):
        answer = await world.looks.submit(_caller(), operation_id=op, look=Look(shape=shape))
        assert answer.outcome is OperationOutcome.COMPLETE
    other = await world.looks.submit(_caller(), operation_id=first, look=Look(shape="bean"))
    assert other.outcome is OperationOutcome.REJECTED
    assert other.payload is not None and other.payload.reason == "operation_conflict"
    assert (await world.get(f"{PEOPLE}/{VIEWER}"))[1]["payload"]["look"]["shape"] == "wide"


@pytest.mark.parametrize("change", [
    {"shape": "<script>"}, {"eyes": "lookUp"}, {"mouth": "beak"}, {"hue": 360}, {"hue": -1},
    {"hue": "78"}, {"wings": "two"},
])
async def test_a_word_outside_the_closed_set_is_refused(world: World, change: Any) -> None:
    look = {"hue": 78, "shape": "circle", "eyes": "happy", "mouth": "grin"}
    assert (await _profile(world, {**look, **change}))[0] == 400
    assert (await world.get(f"{PEOPLE}/{VIEWER}"))[1]["payload"]["look"] is None
    assert (await _profile(world, look))[0] == 200


def test_a_profile_names_nobody_and_leaves_nothing_out() -> None:
    look = {"hue": None, "shape": None, "eyes": None, "mouth": None}
    body = {"id": uuid4(), "kind": "profile", "look": look}
    assert ProfileOperation.model_validate(body)
    for wrong in ({**body, "subject": "person-ada"}, {**body, "look": {"shape": "blob"}}):
        with pytest.raises(ValidationError):
            ProfileOperation.model_validate(wrong)


async def test_nobody_suspended_or_unknown_is_drawn_and_a_merge_keeps_the_survivors_look(
    world: World,
) -> None:
    await world.bindings.set_lifecycle(
        person_id="person-far", lifecycle=PersonLifecycle.SUSPENDED)
    for who in ("person-far", "person-invented"):
        answer = await world.looks.submit(_caller(who), operation_id=uuid4(), look=Look(hue=1))
        assert answer.outcome is OperationOutcome.UNAVAILABLE
    for who, shape in (("person-ada", "blob"), ("person-ben", "bean")):
        await world.looks.submit(_caller(who), operation_id=uuid4(), look=Look(shape=shape))
    await world.bindings.consolidate(survivor="person-ada", former="person-ben")
    _, body = await world.get(PEOPLE)
    assert {i["id"]: i["look"] and i["look"]["shape"] for i in body["payload"]["items"]} == {
        VIEWER: None, "person-ada": "blob"}
