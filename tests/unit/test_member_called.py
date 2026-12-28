"""Whether a name said of a face in a call may be a member's: under either identity backend, the
unit's own members alone, by every name the unit has for them. Generated people."""

from __future__ import annotations

from pathlib import Path

import pytest

from nora.access import IdentityAccess
from nora.app.composition_live_call import member_called
from nora.domain.managed import ManagedMembership, MembershipState, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.persons import Persons
from tests.unit.test_portal_room import (
    ADA,
    BEN,
    GROUP,
    PRIMARY,
    managed_services,
    write_policy,
)


def _files(tmp_path: Path) -> IdentityAccess:
    people = {ADA: PersonRef(ADA, "Ada Example", aliases=("Addie",)),
              "generated-far": PersonRef("generated-far", "Paul")}
    return IdentityAccess.for_files(Persons(people, {}), write_policy(tmp_path))


@pytest.mark.parametrize(("name", "refused"), [
    ("ada", True), ("Addie", True), ("Ada Example", True), ("Paul", False), ("Zoe", False)])
async def test_a_name_of_the_file_is_a_members_only_in_their_unit(tmp_path, name, refused) -> None:
    assert await member_called(_files(tmp_path), PRIMARY, name) is refused


async def test_the_name_a_unit_calls_a_member_by_is_theirs_too() -> None:
    services = managed_services()
    room = Scope(ScopeKind.ROOM, room_scope_id("signal", GROUP))
    services.bindings.memberships[(ADA, room)] = ManagedMembership(
        ADA, room, MembershipState.MEMBER, source="generated")
    services.bindings.scoped_names[(ADA, Scope(ScopeKind.UNIT, PRIMARY))] = ("Captain", "op")
    assert await member_called(services.access, PRIMARY, "captain")
    assert not await member_called(services.access, "another-unit", "captain")
    assert not await member_called(services.access, PRIMARY, BEN)  # known, and no member here


async def test_a_name_of_another_unit_is_never_compared(tmp_path, monkeypatch) -> None:
    compared: list[str] = []
    monkeypatch.setattr("nora.app.composition_live_call.may_mean", lambda _said, called: bool(
        compared.append(called)))
    assert not await member_called(_files(tmp_path), PRIMARY, "Paul")
    assert set(compared) == {"Ada Example", "Addie"}
