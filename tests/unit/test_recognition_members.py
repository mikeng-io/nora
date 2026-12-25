"""Who `members = "included"` covers: active members on a list that not just anyone gets onto, and
only where they can sign in to turn it off."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.face_names import tells_faces
from nora.app.composition_recognition import (
    included_members,
    names_in_rooms,
    recognition,
    room_picture_names,
    ways_in,
    with_member_lists,
)
from nora.config import RecognitionConfig
from nora.domain.access_contract import ANYONE, Action, Effect, Statement
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.people import AuthorityService
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.fakes import FakeRosterSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord

CLOSED, OPEN, ELSEWHERE = (room_scope_id("signal", f"room-{n}") for n in range(3))
#: Who is a member of which rooms: `eli` is only in the one anyone may walk into.
ROOMS = {"ada": (CLOSED,), "bea": (CLOSED, OPEN), "eli": (OPEN,), "sus": (CLOSED,),
         "far": (ELSEWHERE,), "nobody": (), "tel": (CLOSED,), "hid": (CLOSED,), "ops": (CLOSED,)}
#: What each is known by; anybody else by a phone number on Signal.
KNOWN_BY = {"tel": ("telegram", "user_id"), "hid": ("signal", "uuid"),
            "ops": ("discord", "user_id")}
BY_CODE = {("signal", "phone")}
EVERYBODY = [(person,) for person in ROOMS]


async def _access(
    action: Action = Action.SPEAK, *, social_off: str = "",
) -> tuple[IdentityAccess, FakeGrantStore]:
    bindings, grants, registry = FakeBindingStore(), FakeGrantStore(), FakeIdentityRegistry()
    topology = FakeTopologySource(
        rooms={CLOSED: "friends", OPEN: "friends", ELSEWHERE: "others"},
        units={"friends": "home", "others": "home"}, workspaces={"home"})
    for person, rooms in ROOMS.items():
        bindings.people[person] = ManagedPerson(
            person, PersonLifecycle.SUSPENDED if person == "sus" else PersonLifecycle.ACTIVE)
        platform, kind = KNOWN_BY.get(person, ("signal", "phone"))
        known_by = Identifier(platform, kind, f"id-{person}")
        bindings.accounts[person] = ManagedAccount(
            person, person, platform, frozenset({known_by}), AccountState.BOUND)
        bindings.owners[known_by] = person
        await registry.ensure_identity(
            external_id=person, traits={"social": person != social_off})
        for room in rooms:
            await bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, room), member=True, source="sync")
    address = await topology.address_of(Scope(ScopeKind.ROOM, OPEN))
    assert address is not None
    await grants.rebuild(
        await topology.registry(), [Statement(ANYONE, action, address, Effect.ALLOW)])
    return IdentityAccess(
        bindings=bindings, topology=topology, registry=registry,
        authority=AuthorityService(bindings, FakeStatementRecord(), grants, topology)), grants


@pytest.mark.parametrize("action", [Action.SPEAK, Action.VIEW])
async def test_only_active_members_on_a_closed_list_of_the_unit_are_let_in(action: Action) -> None:
    access, _ = await _access(action)
    assert await access.member_units("eli") == ("friends",), "a member there all the same"
    assert await access.let_in(EVERYBODY, "friends", ways_in=BY_CODE) == {("ada",), ("bea",)}
    assert await access.let_in(EVERYBODY, None, ways_in=BY_CODE) == {("ada",), ("bea",), ("far",)}


async def test_nobody_is_let_in_while_access_cannot_tell() -> None:
    access, grants = await _access()
    grants.down = True
    with pytest.raises(RuntimeError, match="cannot be read"):
        await access.let_in(EVERYBODY, "friends", ways_in=BY_CODE)


async def test_whoever_could_not_sign_in_here_is_not_let_in() -> None:
    access, _ = await _access()

    async def let_in(*ways: tuple[str, str]) -> set[str]:
        return {ids[0] for ids in await access.let_in(EVERYBODY, "friends", ways_in=ways)}

    assert await let_in() == set()
    assert await let_in(("whatsapp", "phone")) == set()
    assert await let_in(("discord", "user_id")) == {"ops"}
    assert await let_in(("signal", "phone"), ("discord", "user_id")) == {"ada", "bea", "ops"}


async def test_whoever_turned_social_reading_off_is_not_let_in_nor_is_anybody_on_a_doubt() -> None:
    access, _ = await _access(social_off="ada")
    assert await access.let_in(EVERYBODY, "friends", ways_in=BY_CODE) == {("bea",)}
    del access._registry.identities["bea"]  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="choice could not be read"):
        await access.let_in(EVERYBODY, "friends", ways_in=BY_CODE)


def _cfg(
    *, members: str = "included", backend: str = "managed", door: bool = True,
    codes: bool = True, key: str = "generated", providers: tuple[str, ...] = (),
) -> Any:
    return SimpleNamespace(
        identity=SimpleNamespace(
            backend=backend, managed=SimpleNamespace(sign_in_providers=providers)),
        otp=SimpleNamespace(enabled=codes, secret_env="KEY"),  # noqa: S106 — names a key
        credentials={"KEY": key},
        platforms=tuple((name, SimpleNamespace(enabled=name != "whatsapp"))
                        for name in ("signal", "whatsapp", "telegram", "instagram")),
        api=SimpleNamespace(public=SimpleNamespace(enabled=door)),
        media=SimpleNamespace(recognition=RecognitionConfig(enabled=True, members=members)))


@pytest.mark.parametrize(("settings", "waits"), [
    ({}, False), ({"members": "asked"}, False), ({"door": False}, True),
    ({"backend": "file"}, True), ({"codes": False}, True), ({"key": ""}, True),
    ({"codes": False, "providers": ("discord",)}, False),
    ({"codes": False, "providers": ("telegram",)}, True),
])
async def test_it_waits_until_people_can_sign_in_and_the_start_says_so_once(
    caplog: pytest.LogCaptureFixture, settings: dict[str, Any], waits: bool,
) -> None:
    access, _ = await _access()
    cfg = _cfg(**settings)
    assert (included_members(cfg, access) is not None) == (
        not waits and cfg.media.recognition.members == "included")
    with caplog.at_level(logging.WARNING, logger="nora.app.composition"):
        recognition(cfg, None, access, None, None, None, None)
    assert [r.levelname for r in caplog.records] == (["WARNING"] if waits else [])


def test_the_ways_in_are_those_that_are_on_here() -> None:
    assert ways_in(_cfg()) == {("signal", "phone")}, "no code goes to Telegram or Instagram"
    assert ways_in(_cfg(providers=("discord",))) == {("signal", "phone"), ("discord", "user_id")}
    assert ways_in(_cfg(providers=("discord", "telegram"))) == {
        ("signal", "phone"), ("discord", "user_id")}, "known on Telegram alone is asked first"


def test_members_are_asked_unless_the_operator_says_otherwise() -> None:
    assert RecognitionConfig().members == "asked"


@pytest.mark.parametrize("on", [False, True])
async def test_pictures_of_rooms_have_a_switch_of_their_own_that_is_off(on: bool) -> None:
    assert RecognitionConfig().group_pictures is False
    access, _ = await _access()
    cfg = _cfg(members="asked")
    cfg.media.recognition = RecognitionConfig(enabled=True, group_pictures=on)
    persons = SimpleNamespace(social_off_ids=set)
    engine = create_sql_engine(  # Never connected.
        "postgresql+psycopg://nobody@localhost/none").execution_options(
            item_registration=SimpleNamespace(revisions=None))
    wired = recognition(cfg, engine, access, persons, SimpleNamespace(), None, None)
    assert (wired.loop._rooms is not None) == on, "whether anybody looks at them"
    assert (room_picture_names(cfg, None, access) is not None) == on, "whether anybody is told"
    services = names_in_rooms(cfg, SimpleNamespace(access=access))
    assert services.access.names_in_rooms is on, "and what every other read asks"
    cfg.media.recognition = RecognitionConfig(enabled=False, group_pictures=True)
    assert room_picture_names(cfg, None, access) is None
    assert names_in_rooms(cfg, services).access.names_in_rooms is False


@pytest.mark.parametrize("backend", ["managed", "file"])
@pytest.mark.parametrize("action", [Action.SPEAK, Action.VIEW])
async def test_a_closed_room_of_a_unit_names_people_in_its_pictures_and_its_open_one_does_not(
    backend: str, action: Action,
) -> None:
    if backend == "managed":
        access, grants = await _access(action)
    else:
        listed = tuple(Conversation("signal", frozenset({f"room-{n}"}), who, unit="friends",
                                    primary_id=f"room-{n}")
                       for n, who in enumerate((frozenset({"ada"}), None)))
        access = IdentityAccess.for_files(Persons({}, {}), Policy(
            listed, _by_id={("signal", room.primary_id): room for room in listed}))
    closed, unknown = ("signal", "room-0"), ("signal", "room-9")
    rooms = [closed, ("signal", "room-1"), unknown]
    assert await access.rooms_naming(rooms) == frozenset(), "not switched on"
    access.names_in_rooms = True
    assert await access.rooms_naming(rooms) == {closed}
    if backend == "managed":
        grants.down = True
        with pytest.raises(RuntimeError, match="cannot be read"):
            await access.rooms_naming(rooms)


KNOWN = (frozenset({"id-ada"}), frozenset({"id-bea", "bea-other-form"}), frozenset({"nora"}))
STRANGER = frozenset({"id-of-nobody"})


@pytest.mark.parametrize("action", [Action.SPEAK, Action.VIEW])
async def test_a_chat_is_told_names_only_while_it_is_closed_and_everybody_there_is_known(
    action: Action,
) -> None:
    access, grants = await _access(action)
    chat, opened, unknown = (("signal", f"room-{n}") for n in (0, 1, 9))
    assert not await access.tells_faces(*chat), "nobody reads member lists yet"
    lists = FakeRosterSource(groups={room: KNOWN for _, room in (chat, opened, unknown)})
    registry = SimpleNamespace(self_aliases=lambda: frozenset({"nora"}))
    assert with_member_lists(access, {"signal": lists}, registry) == {"signal": lists}

    assert await access.tells_faces(*chat)
    assert await access.tells_faces("signal", "id-ada"), "a direct chat is its holder's alone"
    assert not await access.tells_faces(*opened), "somebody else may see or write there"
    assert not await access.tells_faces(*unknown)
    assert not await access.tells_faces("telegram", "room-0"), "its members cannot be listed"
    for there in ((*KNOWN, STRANGER), (), (frozenset({"nora"}),)):
        lists.groups[chat[1]] = there
        assert not await access.tells_faces(*chat)
    lists.groups[chat[1]] = KNOWN
    lists.fail = True
    assert not await access.tells_faces(*chat)
    lists.fail, grants.down = False, True
    assert not await access.tells_faces(*chat)


async def test_a_member_list_that_does_not_come_tells_no_name_and_holds_nobody_up() -> None:
    access, _ = await _access()

    class _Stuck:
        async def scope(self) -> Any:
            await asyncio.Event().wait()

    told = tells_faces(access, lambda platform, chat: _Stuck(), seconds=0.01)  # type: ignore[arg-type, return-value]
    assert not await told("signal", "room-0")
