"""Under managed identity a room's people come from the grants, and an account's holder from the
bindings, whatever policy.toml still lists."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nora.agent.room import Room
from nora.app.composition_platforms import _presence_preflight
from nora.computer.wire import _computer_scope_resolver
from nora.conversation.adapters.tools.query import _make__source_name_of
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.computer import computer_dm_scope, dm_scope_id
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.presence_circles import CircleUnavailableError
from nora.engagement.context import TranscriptInjection
from nora.obs.metrics import Metrics
from nora.people.app.managed import ManagedServices
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRecordStore, FakeRosterSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

HELD, OTHER, FILED = "generated-held", "generated-other", "generated-filed"
UNIT, ROOM, OPEN, PRIVATE = "generated-unit", "generated-room", "generated-open", "100000150"
ROOMS = tuple(
    Conversation(platform, frozenset({cid}), frozenset({FILED}), primary_id=cid, unit=UNIT)
    for platform, cid in (("signal", ROOM), ("signal", OPEN), ("telegram", PRIVATE)))
POLICY = Policy(ROOMS, _by_id={(r.platform, r.primary_id): r for r in ROOMS})


async def _world() -> SimpleNamespace:
    """`HELD` may view one room and holds the private chat; anyone may view the open room."""
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), FakeGrantStore()
    topology = FakeTopologySource(
        rooms={room_scope_id(r.platform, r.primary_id): (UNIT, False) for r in ROOMS},
        units={UNIT: "generated-ws"}, workspaces={"generated-ws"})
    services = ManagedServices(bindings, statements, grants, topology,
                               FakeIdentityRegistry(), FakeLinkRequests())
    for person, platform, kind, value in (
        (HELD, "telegram", "user_id", PRIVATE), (OTHER, "signal", "phone", "+85290000151"),
    ):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(f"account-{person}", person, platform, frozenset({
                Identifier(platform, kind, value)}), AccountState.BOUND))
    for subject, cid in ((Identity(HELD), ROOM), (ANYONE, OPEN)):
        room = await topology.address_of(Scope(ScopeKind.ROOM, room_scope_id("signal", cid)))
        assert room is not None
        await statements.change(
            add=(Statement(subject, Action.VIEW, room, Effect.ALLOW, authored()),),
            operation_id=f"view-{cid}")
    await services.authority.publish()
    await services.access.refresh_aliases(ttl_seconds=0)
    return SimpleNamespace(access=services.access, grants=grants)


async def test_a_rooms_people_are_who_may_view_it_and_an_unanswered_check_is_no_answer():
    world = await _world()
    asked = [("signal", ROOM), ("signal", OPEN), ("signal", "generated-unknown")]

    assert await world.access.audiences(asked) == (frozenset({HELD}), None, frozenset())
    world.grants.down = True
    with pytest.raises(LookupError):
        await world.access.audiences(asked)


async def test_a_private_chats_computer_is_its_account_holders_and_never_the_listed_persons():
    scope_for = _computer_scope_resolver(POLICY, None, (await _world()).access)

    assert scope_for("telegram", PRIVATE, "dm") == computer_dm_scope(dm_scope_id(HELD, UNIT))
    assert scope_for("signal", ROOM, "dm") == ""  # nobody's address, whoever the file lists


async def test_what_a_platform_recorded_names_the_person_who_did_it():
    access = (await _world()).access
    assembler = TranscriptInjection(
        audit=FakeRecordStore(), persons=access.persons_view(), context_window=10,
        metrics=Metrics(), access=access)
    name_of = _make__source_name_of(SimpleNamespace(
        persons=access.persons_view(),
        room=Room(platform="telegram", conversation_id="r", roster_source=None, access=access)))

    assert assembler._obs_actor_name("telegram", PRIVATE) == HELD
    assert assembler._obs_actor_name("telegram", PRIVATE, known=False) is None
    assert (name_of("telegram", PRIVATE), name_of("telegram", "100000199")) == (HELD, None)


async def test_the_startup_check_holds_each_room_against_the_circles_shared_now(
    monkeypatch, caplog,
):
    access, metrics = (await _world()).access, Metrics()

    async def circles():
        return {"generated-circle": frozenset({OTHER})}

    async def check(room: str, account: str) -> float:
        await _presence_preflight(
            POLICY, {"signal": FakeRosterSource(groups={room: (frozenset({account}),)})},
            Persons({}, {}), (), metrics, access=access)
        return metrics.get("nora_presence_circle_subset_ok", circle="generated-circle",
                           platform="signal", conversation=room)

    monkeypatch.setattr(access, "current_circles", circles)
    assert await check(ROOM, "+85290000151") == 1.0
    await check(ROOM, "+85290000199")  # nobody's account: the files are not where to name it
    assert "until the identity service has registered them" in caplog.text
    assert "identity.toml" not in caplog.text

    async def unread():
        raise CircleUnavailableError("generated")

    monkeypatch.setattr(access, "current_circles", unread)
    await check(ROOM, "+85290000151")  # the check is left out, and startup goes on
