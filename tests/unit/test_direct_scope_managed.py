"""Under managed identity, a direct room keyed by any of an account's addresses is found."""

from __future__ import annotations

from pathlib import Path

import pytest

from nora.access import IdentityAccess
from nora.app.direct_scope import direct_scope_for
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.people.app.managed import ManagedServices
from nora.policy import load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

ADA_UUID = "a0000000-0000-4000-8000-000000000001"
ADA_LID = "100000000011"


def _policy(tmp_path: Path, rooms: tuple[tuple[str, str], ...]):
    entries = "".join(
        f'\n[[conversations]]\nplatform = "{platform}"\nid = "{id_}"\n'
        f'label = "Ada {n}"\npersons = ["p1"]\nunit = "u1"\n'
        for n, (platform, id_) in enumerate(rooms)
    )
    path = tmp_path / "policy.toml"
    path.write_text(
        'default = "deny"\n\n[dm]\npersons = ["p1"]\n\n'
        '[units.u1]\nworkspace = "ws"\nprimary = true\n' + entries
    )
    return load_policy(path)


async def _managed(rooms: tuple[tuple[str, str], ...]) -> tuple[IdentityAccess, FakeBindingStore]:
    """Ada holds a Signal account (UUID and phone) and a WhatsApp account (phone and LID)."""
    bindings, statements = FakeBindingStore(), FakeStatementRecord()
    topology = FakeTopologySource(
        rooms={room_scope_id(*room): ("u1", False) for room in rooms},
        units={"u1": "ws"}, workspaces={"ws"}, primary_unit="u1",
    )
    registry = FakeIdentityRegistry()
    services = ManagedServices(
        bindings, statements, FakeGrantStore(), topology, registry, FakeLinkRequests(),
    )
    accounts = (
        ("signal", {("uuid", ADA_UUID), ("phone", "+85200000001")}),
        ("whatsapp", {("phone", "+85200000011"), ("lid", ADA_LID)}),
    )
    for n, (platform, identifiers) in enumerate(accounts):
        await bindings.register(
            person=ManagedPerson(person_id="p1", lifecycle=PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                account_id=f"acct-{n}", person_id="p1", platform=platform,
                identifiers=frozenset(Identifier(platform, k, v) for k, v in identifiers),
                state=AccountState.BOUND,
            ),
        )
    registry.identities["p1"] = {"id": "kratos-p1", "state": "active", "traits": {}}
    unit = await topology.address_of(Scope(ScopeKind.UNIT, "u1"))
    assert unit is not None
    grants = [Statement(Identity("p1"), Action.DIRECT, unit, Effect.ALLOW, authored())]
    for room in rooms:
        address = await topology.address_of(Scope(ScopeKind.ROOM, room_scope_id(*room)))
        assert address is not None
        grants.append(Statement(Identity("p1"), Action.SPEAK, address, Effect.ALLOW, authored()))
    await statements.change(add=tuple(grants), operation_id="seed-ada")
    await services.authority.publish()
    access = IdentityAccess(bindings=bindings, authority=services.authority,
                            topology=topology, registry=registry)
    return access, bindings


@pytest.mark.parametrize("room", [
    ("signal", "+85200000001"),
    ("whatsapp", f"{ADA_LID}@lid"),
    ("whatsapp", "85200000011@s.whatsapp.net"),
], ids=["signal-phone-beside-uuid", "whatsapp-lid", "whatsapp-phone"])
async def test_a_room_keyed_by_any_address_of_the_account_is_in_scope(tmp_path, room) -> None:
    access, bindings = await _managed((room,))

    scope = await direct_scope_for("p1", policy=_policy(tmp_path, (room,)), access=access,
                                   bindings=bindings)

    assert scope is not None and scope.rooms == (room,)


async def test_both_accounts_rooms_are_in_one_scope(tmp_path) -> None:
    rooms = (("signal", "+85200000001"), ("whatsapp", f"{ADA_LID}@lid"))
    access, bindings = await _managed(rooms)

    scope = await direct_scope_for("p1", policy=_policy(tmp_path, rooms), access=access,
                                   bindings=bindings)

    assert scope is not None and scope.rooms == tuple(sorted(rooms))
