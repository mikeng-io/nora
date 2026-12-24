"""Who `members = "included"` covers: active members on a list that not just anyone gets onto, and
only where they can sign in to turn it off."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.app.composition_recognition import included_members, recognition
from nora.config import RecognitionConfig
from nora.domain.access_contract import ANYONE, Action, Effect, Statement
from nora.domain.managed import ManagedPerson, PersonLifecycle, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.people import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord

CLOSED, OPEN, ELSEWHERE = (room_scope_id("signal", f"room-{n}") for n in range(3))
#: Who is a member of which rooms: `eli` is only in the one anyone may walk into.
ROOMS = {"ada": (CLOSED,), "bea": (CLOSED, OPEN), "eli": (OPEN,), "sus": (CLOSED,),
         "far": (ELSEWHERE,), "nobody": ()}
EVERYBODY = [(person,) for person in ROOMS]


async def _access(action: Action = Action.SPEAK) -> tuple[IdentityAccess, FakeGrantStore]:
    bindings, grants = FakeBindingStore(), FakeGrantStore()
    topology = FakeTopologySource(
        rooms={CLOSED: "friends", OPEN: "friends", ELSEWHERE: "others"},
        units={"friends": "home", "others": "home"}, workspaces={"home"})
    for person, rooms in ROOMS.items():
        bindings.people[person] = ManagedPerson(
            person, PersonLifecycle.SUSPENDED if person == "sus" else PersonLifecycle.ACTIVE)
        for room in rooms:
            await bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, room), member=True, source="sync")
    address = await topology.address_of(Scope(ScopeKind.ROOM, OPEN))
    assert address is not None
    await grants.rebuild(
        await topology.registry(), [Statement(ANYONE, action, address, Effect.ALLOW)])
    return IdentityAccess(
        bindings=bindings, topology=topology, registry=FakeIdentityRegistry(),
        authority=AuthorityService(bindings, FakeStatementRecord(), grants, topology)), grants


@pytest.mark.parametrize("action", [Action.SPEAK, Action.VIEW])
async def test_only_active_members_on_a_closed_list_of_the_unit_are_let_in(action: Action) -> None:
    access, _ = await _access(action)
    assert await access.member_units("eli") == ("friends",), "a member there all the same"
    assert await access.let_in(EVERYBODY, "friends") == {("ada",), ("bea",)}
    assert await access.let_in(EVERYBODY, None) == {("ada",), ("bea",), ("far",)}


async def test_nobody_is_let_in_while_access_cannot_tell() -> None:
    access, grants = await _access()
    grants.down = True
    with pytest.raises(RuntimeError, match="cannot be read"):
        await access.let_in(EVERYBODY, "friends")


def _cfg(*, members: str = "included", backend: str = "managed", door: bool = True) -> Any:
    return SimpleNamespace(
        identity=SimpleNamespace(backend=backend),
        api=SimpleNamespace(public=SimpleNamespace(enabled=door)),
        media=SimpleNamespace(recognition=RecognitionConfig(enabled=True, members=members)))


@pytest.mark.parametrize(("settings", "waits"), [
    ({}, False), ({"members": "asked"}, False), ({"door": False}, True),
    ({"backend": "file"}, True),
])
async def test_it_waits_until_people_can_sign_in_and_the_start_says_so_once(
    caplog: pytest.LogCaptureFixture, settings: dict[str, Any], waits: bool,
) -> None:
    access, _ = await _access()
    cfg = _cfg(**settings)
    assert (included_members(cfg, access) is not None) == (settings == {})
    with caplog.at_level(logging.WARNING, logger="nora.app.composition"):
        recognition(cfg, None, access, None, None, None, None)
    assert [r.levelname for r in caplog.records] == (["WARNING"] if waits else [])


def test_members_are_asked_unless_the_operator_says_otherwise() -> None:
    assert RecognitionConfig().members == "asked"
