"""The portal room: a person's own room on Nora's surface, reachable by its holder alone and only
while they are allowed `direct`; listed nowhere, shared with nothing. Generated placeholders."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.app.report import render_groups
from nora.computer.wire import _computer_scope_resolver
from nora.documents.wire import ClearedReaders
from nora.domain.access_contract import (
    ANYONE,
    INSTANCE_ACTIONS,
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.documents import DocumentAuthority, DocumentSummary
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL, split_room
from nora.domain.managed import (
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.domain.resource_registry import INSTANCE, unit_address
from nora.engagement.slot_keys import resolve_room
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed import ManagedServices
from nora.people.wire import unit_rooms
from nora.persons import Persons
from nora.platform.signal.directory import SignalGroup
from nora.policy import Policy, PolicyError, load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.statement_record import FakeStatementRecord

PRIMARY = "generated-home"
GROUP = "generated-group"
ADA, BEN, ADMIN = "generated-ada", "generated-ben", "generated-admin"
OLD = "generated-ada-before"
SUS = "generated-suspended"
NOBODY = "generated-nobody"
TOOL = "generated-tool"

PEOPLE = f"""
[dm]
persons = ["{ADA}", "{SUS}"]
[admin]
persons = ["{ADMIN}"]
"""
ROOM = f"""
[[conversations]]
platform = "signal"
id = "{GROUP}"
label = "Generated group"
unit = "{PRIMARY}"
home_room = true
persons = ["{ADA}", "{BEN}", "{ADMIN}"]
"""


def write_policy(
    tmp_path: Path, *, primary: bool = True, people: bool = True, extra: str = "",
) -> Policy:
    """`people`: Ada allowed direct and an admin; without it nothing makes a unit primary
    but `primary`."""
    unit = f'[units.{PRIMARY}]\n'
    if primary:
        unit += f'primary = true\ndirect_tools = ["{TOOL}"]\n'
    path = tmp_path / "policy.toml"
    path.write_text((PEOPLE if people else "") + unit + ROOM + extra)
    return load_policy(path)


def file_persons() -> Persons:
    people = {pid: PersonRef(pid, f"Name of {pid}") for pid in (ADA, BEN, ADMIN, SUS)}
    return Persons(people, {}, _subject_aliases={OLD: ADA}, _suspended=frozenset({SUS}))


def managed_services(grants: Any = None) -> ManagedServices:
    bindings = FakeBindingStore()
    for pid in (ADA, BEN, ADMIN):
        bindings.people[pid] = ManagedPerson(pid, PersonLifecycle.ACTIVE, display_name=pid)
    bindings.people[SUS] = ManagedPerson(SUS, PersonLifecycle.SUSPENDED)
    bindings.aliases[OLD] = ADA
    topology = FakeTopologySource(
        rooms={room_scope_id("signal", GROUP): (PRIMARY, False)},
        units={PRIMARY}, primary_unit=PRIMARY,
    )
    return ManagedServices(
        bindings, FakeStatementRecord(), grants or FakeGrantStore(), topology,
        FakeIdentityRegistry(), FakeLinkRequests(),
    )


@pytest.fixture(params=["file", "managed"])
async def access(request, tmp_path) -> IdentityAccess:
    if request.param == "file":
        return IdentityAccess.for_files(file_persons(), write_policy(tmp_path))
    services = managed_services()
    await grant(services, allow(ADA, Action.DIRECT, unit_address(PRIMARY)))
    return services.access


# --- policy ------------------------------------------------------------------


def test_a_portal_room_is_made_on_the_spot_and_listed_nowhere(tmp_path):
    policy = write_policy(tmp_path)

    room = policy.conversation(PORTAL, ADA)

    assert room is not None
    assert (room.unit, room.persons, room.ids, room.primary_id) == (
        PRIMARY, frozenset({ADA}), frozenset({ADA}), ADA)
    assert (room.tools, room.location, room.label, room.proactive) == (
        frozenset({TOOL}), False, "", False)
    assert split_room(f"{PORTAL}:{ADA}") == (PORTAL, ADA)
    assert PORTAL not in {r.platform for r in policy.rooms()}
    assert ResourceAddress(ResourceKind.DIRECT_ROOM, BEN) not in {
        held.address for held in policy.registry.registered()}
    assert PORTAL not in {r.platform for r in policy.home_rooms().values()}
    assert policy.registry.location_flags(PRIMARY) == {False}


def test_a_conversations_entry_on_the_portal_is_refused(tmp_path):
    with pytest.raises(PolicyError, match="portal"):
        write_policy(tmp_path, extra=ROOM.replace('"signal"', f'"{PORTAL}"'))


# --- access: done when 1 -----------------------------------------------------


def allow(who: str | None, action: Action, where: ResourceAddress) -> Statement:
    subject = ANYONE if who is None else Identity(who)
    return Statement(subject, action, where, Effect.ALLOW, authored())


def deny(who: str, action: Action, where: ResourceAddress) -> Statement:
    return Statement(Identity(who), action, where, Effect.DENY, authored())


_OPERATIONS = itertools.count()


async def grant(services: Any, *statements: Statement, release: tuple = ()) -> None:
    out = await services.statements.change(
        add=statements, release=release, operation_id=f"op-portal-{next(_OPERATIONS)}")
    assert out.status is OutcomeStatus.COMPLETE, out
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE


UNIT_AT = unit_address(PRIMARY)
ADA_DIRECT = allow(ADA, Action.DIRECT, UNIT_AT)


@dataclass(frozen=True)
class Case:
    name: str
    statements: tuple[Statement, ...]
    asker: str | None
    allowed: bool


MANAGED_CASES = (
    Case("the holder allowed direct", (ADA_DIRECT,), ADA, True),
    Case("the holder without direct", (), ADA, False),
    Case("the holder denied direct on the unit",
         (ADA_DIRECT, deny(ADA, Action.DIRECT, UNIT_AT)), ADA, False),
    Case("the holder denied direct on the instance",
         (ADA_DIRECT, deny(ADA, Action.DIRECT, INSTANCE)), ADA, False),
    Case("another person allowed direct",
         (ADA_DIRECT, allow(BEN, Action.DIRECT, UNIT_AT)), BEN, False),
    Case("an admin of the unit",
         (ADA_DIRECT, *(allow(BEN, action, UNIT_AT)
                       for action in MANAGEMENT_ACTIONS - INSTANCE_ACTIONS)),
         BEN, False),
    Case("one with view on the unit", (
        ADA_DIRECT, allow(BEN, Action.VIEW, UNIT_AT), allow(BEN, Action.SPEAK, UNIT_AT),
    ), BEN, False),
    Case("one with view on the instance", (
        ADA_DIRECT, allow(BEN, Action.VIEW, INSTANCE),
        allow(BEN, Action.SPEAK, INSTANCE),
    ), BEN, False),
    Case("nobody named, with anyone allowed on the unit", (
        ADA_DIRECT, allow(None, Action.VIEW, UNIT_AT), allow(None, Action.SPEAK, UNIT_AT),
    ), None, False),
)


async def assert_managed_portal_access(services: Any) -> None:
    """Every case of `MANAGED_CASES` on Ada's portal room, through the contract's own answer;
    a statement naming the room is refused; a later `direct` works on the same objects."""
    held: tuple[Statement, ...] = ()
    for case in MANAGED_CASES:
        await grant(services, *case.statements, release=held)
        held = case.statements
        for permit in ("speak", "view"):
            verdict = await services.access.permitted(
                platform=PORTAL, conversation_id=ADA, person_id=case.asker, permit=permit)
            assert verdict.allowed is case.allowed, (case.name, permit, verdict)
    refused = await services.statements.change(add=(
        allow(BEN, Action.VIEW, ResourceAddress(ResourceKind.DIRECT_ROOM, ADA)),
    ), operation_id="op-names-the-room")
    assert refused.status is not OutcomeStatus.COMPLETE
    assert not (await services.access.permitted(
        platform=PORTAL, conversation_id=ADA, person_id=BEN, permit="view")).allowed

    await grant(services, release=held)
    assert not (await services.access.permitted(
        platform=PORTAL, conversation_id=ADA, person_id=ADA)).allowed
    await grant(services, ADA_DIRECT)
    assert (await services.access.permitted(
        platform=PORTAL, conversation_id=ADA, person_id=ADA)).allowed


async def test_only_the_holder_allowed_direct_reaches_their_portal_room_managed():
    await assert_managed_portal_access(managed_services())


@pytest.mark.parametrize(("holder", "asker", "allowed"), [
    (ADA, ADA, True),          # the holder, listed in [dm]
    (BEN, BEN, False),         # the holder, not allowed direct
    (SUS, SUS, False),         # the holder, suspended
    (ADA, BEN, False),         # another person, a member of the unit's room
    (ADA, ADMIN, False),       # an admin
    (ADA, None, False),        # nobody named
])
async def test_only_the_holder_allowed_direct_reaches_their_portal_room_file(
    tmp_path, holder, asker, allowed,
):
    access = IdentityAccess.for_files(file_persons(), write_policy(tmp_path))
    for permit in ("speak", "view"):
        verdict = await access.permitted(
            platform=PORTAL, conversation_id=holder, person_id=asker, permit=permit)
        assert verdict.allowed is allowed


# --- identity ----------------------------------------------------------------


async def test_a_portal_address_is_its_canonical_active_person(access):
    assert (await access.resolve_ref(PORTAL, ADA)).person_id == ADA
    assert (await access.resolve_ref(PORTAL, OLD)).person_id == ADA
    for nobody in (SUS, NOBODY):
        assert await access.resolve_ref(PORTAL, nobody) is None
        assert await access.direct_owner(PORTAL, nobody) is None
        assert await access.platform_ids(PORTAL, nobody) == frozenset()
        assert await access.room_refs(PORTAL, nobody) == ()
        assert not await access.scope_admitted(PORTAL, nobody)
    assert await access.direct_owner(PORTAL, OLD) == ADA
    assert await access.platform_ids(PORTAL, OLD) == frozenset({ADA})
    assert [r.person_id for r in await access.room_refs(PORTAL, ADA)] == [ADA]
    assert await access.direct_addresses(PORTAL) == frozenset({ADA, BEN, ADMIN})
    assert await access.scope_admitted(PORTAL, ADA)
    assert [await access.direct_holder(PORTAL, who) for who in (ADA, OLD, SUS, NOBODY)] == [
        ADA, ADA, None, None]
    assert await access.resolve_account(PORTAL, ADA) is None  # the portal holds no account


async def test_who_holds_a_web_chat_is_never_nobody_while_people_cannot_be_read():
    services = managed_services()
    services.bindings.down = True
    for who in (ADA, OLD, SUS, NOBODY):
        with pytest.raises(RuntimeError):
            await services.access.direct_holder(PORTAL, who)


async def test_a_portal_rooms_people_are_its_holder_with_no_roster_asked(access):
    view = await Room(
        platform=PORTAL, conversation_id=ADA, roster_source=None, access=access).scope()

    assert view.available and [p.person_id for p in view.people] == [ADA]


class _Counting:
    """The managed authority, counting the access questions asked of it."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.asked = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def check_many(self, questions):
        self.asked += len(questions)
        return await self._inner.check_many(questions)


async def test_a_managed_portal_read_reads_its_own_room_and_asks_nothing_of_it(tmp_path):
    services = managed_services()
    counting = _Counting(services.authority)
    access = IdentityAccess(
        bindings=services.bindings, authority=counting, topology=FileTopologySource(
            write_policy(tmp_path)), registry=services.registry)
    lineage = LineagePolicy.from_policy(write_policy(tmp_path), access=access, mode="on")

    group = await lineage.read_room(platform="signal", conversation_id=GROUP)
    asked_by_group = counting.asked
    portal = await lineage.read_room(platform=PORTAL, conversation_id=ADA)
    merged = await lineage.read_room(platform=PORTAL, conversation_id=OLD)

    assert group.room is not None and asked_by_group > 0
    assert portal.room is not None and portal.room.in_room == frozenset({ADA})
    assert merged.room is not None and merged.room.in_room == frozenset({ADA})
    assert counting.asked == 3 * asked_by_group  # the portal room adds no question


# --- listing: done when 2 ----------------------------------------------------


async def listings(policy: Policy) -> tuple:
    """What lists or addresses rooms: the directory of rooms and units, `GET` rooms' scopes,
    relay candidates, the bridge's rooms and `nora groups`."""
    groups = [SignalGroup(id=GROUP, name="Generated group", is_member=True, is_blocked=False,
                          members=())]
    return (
        policy.rooms(),
        tuple(sorted(str(h) for h in policy.registry.registered())),
        policy.home_rooms(),
        dict(unit_rooms(policy).unit_rooms),
        await FileTopologySource(policy).scopes(),
        tuple(c for c in policy.rooms() if c.unit == PRIMARY),
        render_groups(groups=groups, policy=policy, policy_path="p", base_url="u"),
    )


async def test_everything_that_lists_rooms_answers_the_same_with_and_without_portal_rooms(
    tmp_path,
):
    with_portal = write_policy(tmp_path, people=False)
    (tmp_path / "plain").mkdir()
    without = write_policy(tmp_path / "plain", primary=False, people=False)

    assert with_portal.conversation(PORTAL, ADA) is not None
    assert without.conversation(PORTAL, ADA) is None
    assert await listings(with_portal) == await listings(without)


# --- no primary unit: done when 7 --------------------------------------------


async def test_without_a_primary_unit_there_is_no_portal_room_anywhere(tmp_path):
    policy = write_policy(tmp_path, primary=False, people=False)
    access = IdentityAccess.for_files(file_persons(), policy)
    retrieval = RetrievalAccess(access, LineagePolicy.from_policy(policy, access=access))

    assert policy.conversation(PORTAL, ADA) is None
    assert policy.registry.address_of(Scope(ScopeKind.ROOM, f"{PORTAL}/{ADA}")) is None
    assert policy.registry.lookup(ResourceAddress(ResourceKind.DIRECT_ROOM, ADA)) is None
    assert resolve_room(policy, f"{PORTAL}:{ADA}") is None
    assert (await access.permitted(platform=PORTAL, conversation_id=ADA, person_id=ADA)
            ).verdict is Verdict.UNKNOWN_SCOPE
    assert not await access.scope_admitted(PORTAL, ADA)
    _, keys, direct = await retrieval.unit_room_index(PRIMARY)
    assert not any(ref.startswith(f"{PORTAL}:") for ref in (*keys, *direct))


async def test_the_unit_index_finds_a_portal_room_by_its_full_reference_only(access, tmp_path):
    policy = write_policy(tmp_path)
    retrieval = RetrievalAccess(access, LineagePolicy.from_policy(policy, access=access))
    await access.person_refs()  # the managed alias snapshot the index reads

    _, keys, direct = await retrieval.unit_room_index(PRIMARY)

    assert keys[f"{PORTAL}:{ADA}"] == keys[f"{PORTAL}:{OLD}"] == f"{PORTAL}:{ADA}"
    assert {f"{PORTAL}:{ADA}", f"{PORTAL}:{OLD}", f"{PORTAL}:{BEN}"} <= direct
    assert ADA not in keys and OLD not in keys
    assert f"{PORTAL}:{SUS}" not in keys


# --- workspace and documents: done when 9 and 10 -----------------------------


def test_no_workspace_is_ever_answered_for_a_portal_room(tmp_path):
    policy = write_policy(tmp_path)
    scope_for = _computer_scope_resolver(
        policy, None, IdentityAccess.for_files(file_persons(), policy))

    assert scope_for(PORTAL, ADA, "dm") == ""
    assert scope_for(PORTAL, ADA, "group") == ""


async def test_a_document_filed_in_a_portal_room_is_seen_by_its_holder_alone(access, tmp_path):
    readers = ClearedReaders(
        access, LineagePolicy.from_policy(write_policy(tmp_path), access=access))
    filed = DocumentSummary(
        UUID(int=1), PORTAL, ADA, ADA, "Generated title", 1,
        datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
    over_the_unit = DocumentAuthority(
        unit=PRIMARY, rooms=frozenset({(PORTAL, ADA)}), session_id=1, alone=True)

    for who in (ADA, OLD):
        assert (await readers.oneself(who)).may_read(filed)
    for other in (BEN, ADMIN, SUS, NOBODY):
        assert not (await readers.oneself(other)).may_read(filed)
    assert not (await readers.in_room(PORTAL, ADA, over_the_unit)).may_read(filed)
    over_her_chat = replace(over_the_unit, chat=(PORTAL, ADA))
    assert (await readers.in_room(PORTAL, ADA, over_her_chat)).may_read(filed)


async def test_a_write_names_the_portal_rooms_a_read_knows_and_no_others(access, tmp_path):
    """One way of knowing the room: a former id and the handle a prompt shows lead to it too."""
    policy = write_policy(tmp_path)
    _, keys, direct = await RetrievalAccess(
        access, LineagePolicy.from_policy(policy, access=access)).unit_room_index(PRIMARY)
    writes = AdmissionIdentity(None, policy, access=access)
    known = {ref: key for ref, key in keys.items() if ref.startswith(f"{PORTAL}:")}

    assert known[f"{PORTAL}:{OLD}"] == f"{PORTAL}:{ADA}"
    for ref, key in known.items():
        room = await writes.room(ref, PRIMARY)
        assert room is not None and (room.id, room.is_dm, room.location) == (key, True, False)
        assert ref in direct
        assert await writes.room(room_handle(key), PRIMARY, platform=PORTAL) == room
    for ref in (f"{PORTAL}:{NOBODY}", f"{PORTAL}:{SUS}", ADA):
        assert await writes.room(ref, PRIMARY) is None
    assert await writes.room(f"{PORTAL}:{ADA}", "generated-affiliate") is None
