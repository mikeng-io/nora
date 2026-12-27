"""File listings, access verdicts, and suspension at the selected backend."""

import json

import pytest

from nora._file_access import file_verdict
from nora.access import IdentityAccess
from nora.domain.access_contract import (
    ANYONE,
    MANAGEMENT_ACTIONS,
    Action,
    Admin,
    Effect,
    Identity,
    PrivateConversationUser,
    Question,
    ResourceKind,
    RoomUser,
    Statement,
    Verdict,
    authored,
    expand,
)
from nora.domain.managed import OutcomeStatus, PersonLifecycle, room_scope_id
from nora.domain.managed import Verdict as CheckVerdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import room_address, space_address
from nora.people.adapters.file_backend import (
    FileBindingStore,
    FileGrantStore,
    FileStatementRecord,
    FileTopologySource,
)
from nora.people.app.managed_authority import AuthorityService
from nora.persons import Persons, load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import PolicyError, load_policy
from nora.testing.access_conformance import (
    DESIGN_GROUPS,
    R2,
    R3,
    RU,
    S2,
    VERDICT_CASES,
    R,
    S,
    ask,
    direct_room,
)

GUILD = "100000000000000111"
SECOND_GUILD = "100000000000000112"
ROOM = "test-room"
ALIAS = "test-alias"
MEMBER = Identity("person-a")
PRIVATE = Identity("person-b")
ADMIN = Identity("person-c")
SCOPE = Scope(ScopeKind.ROOM, room_scope_id("signal", ROOM))
PRIMARY = Scope(ScopeKind.UNIT, "home")
PHONE_A = "+85200000001"
PHONE_B = "+85200000002"

POLICY = f"""
[units.home]
workspace = "home"
primary = true

[units.work]
workspace = "work"

[[conversations]]
platform = "signal"
id = "{ROOM}"
also_ids = ["{ALIAS}"]
label = "Named room"
unit = "home"
persons = ["{MEMBER.id}"]

[[conversations]]
platform = "discord"
guild = "{GUILD}"
label = "Open server"
unit = "work"
persons = "*"
"""


def _policy(tmp_path, body=POLICY, *, channels=None):
    path = tmp_path / "policy.toml"
    path.write_text(body)
    return load_policy(path, channels=channels)


def test_listings_expand_to_their_statements(tmp_path):
    policy = _policy(tmp_path, POLICY + f"""
[dm]
persons = ["{PRIVATE.id}"]

[admin]
persons = ["{ADMIN.id}"]
""")
    expected = expand((
        RoomUser(MEMBER, room_address("signal", ROOM)),
        RoomUser(ANYONE, space_address("discord", GUILD)),
        PrivateConversationUser(PRIVATE),
        Admin(ADMIN),
    ), policy.registry)
    assert policy.statements == expected.statements
    assert not expected.without_private_conversation
    assert policy.dm_persons == {PRIVATE.id}


_SPACES = {S: (GUILD, "u"), S2: (SECOND_GUILD, "u")}
_ROOMS = {
    R: ("discord", f"{GUILD}/room", "u"),
    R2: ("discord", f"{SECOND_GUILD}/room", "u"),
    RU: ("signal", "room-u", "u"),
    R3: ("signal", "room-u2", "u2"),
}


def _case_policy(tmp_path, case):
    listings = case.listings

    def people(address):
        subjects = [row.subject for row in listings
                    if isinstance(row, RoomUser) and row.resource == address]
        return json.dumps("*" if ANYONE in subjects else [s.id for s in subjects])

    parts = [
        '[units.u]\nworkspace = "w"\nprimary = true',
        '[units.u2]\nworkspace = "w"',
    ]
    for address, (guild, unit) in _SPACES.items():
        parts.append(
            '[[conversations]]\nplatform = "discord"\n'
            f'guild = "{guild}"\nunit = "{unit}"\nlabel = "{address.key}"\n'
            f'persons = {people(address)}'
        )
    discovered = {}
    for address, (platform, cid, unit) in _ROOMS.items():
        persons = people(address)
        if platform == "discord" and persons == "[]":
            guild, channel = cid.split("/")
            discovered[guild] = {channel: address.key}
            continue
        parts.append(
            f'[[conversations]]\nplatform = "{platform}"\nid = "{cid}"\nunit = "{unit}"\n'
            f'label = "{address.key}"\npersons = {persons}'
        )
    for table, role in (("dm", PrivateConversationUser), ("admin", Admin)):
        ids = json.dumps([row.identity.id for row in listings if isinstance(row, role)])
        parts.append(f"[{table}]\npersons = {ids}")
    return _policy(
        tmp_path, "\n\n".join(parts), channels=StaticChannelDirectory(discovered, threads={}),
    )


@pytest.mark.parametrize(
    "case",
    [case for case in VERDICT_CASES if case.group in DESIGN_GROUPS and not case.statements],
    ids=lambda case: case.name,
)
async def test_one_function_answers_every_file_check(tmp_path, case):
    question = case.question
    statements = expand(case.listings, case.registry).statements
    verdict = file_verdict(case.registry, statements, question)
    assert verdict is case.expected

    kind = question.resource.kind
    if kind in (ResourceKind.DIRECT_ROOM, ResourceKind.SPACE):
        return

    policy = _case_policy(tmp_path, case)
    grants = FileGrantStore(policy)
    topology = FileTopologySource(policy)
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    permit = question.action.value
    person_id = question.sender.id if question.sender else None
    allowed = verdict is Verdict.ALLOWED
    expected = CheckVerdict.ALLOWED if allowed else CheckVerdict.DENIED

    if kind is ResourceKind.GROUP_ROOM:
        platform, cid, _ = _ROOMS.get(question.resource, ("signal", "unregistered", "u"))
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, cid))
        if question.resource not in _ROOMS:
            expected = CheckVerdict.UNKNOWN_SCOPE
        if question.action is Action.SPEAK:
            assert policy.is_allowed(
                platform=platform, conversation_id=cid, person_id=person_id,
            ) is allowed
            assert (await access.permitted(
                platform=platform, conversation_id=cid, person_id=person_id,
            )).verdict is expected
    else:
        scope_kind = ScopeKind.UNIT if kind is ResourceKind.UNIT else ScopeKind.WORKSPACE
        scope = Scope(scope_kind, question.resource.key)

    if person_id is not None:
        assert (await access.check(scope=scope, person_id=person_id, permit=permit)
                ).verdict is expected
        addr = await topology.address_of(scope)
        if addr is not None:
            (grant_result,) = await grants.ask(
                (Question(Identity(person_id), False, question.action, addr),),
                await topology.registry(),
            )
            assert grant_result.verdict is expected


async def test_an_admin_holds_the_role_table_and_writes_nothing(tmp_path):
    policy = _policy(
        tmp_path,
        POLICY + f"""
[admin]
persons = ["{ADMIN.id}"]

[dm]
persons = ["{PRIVATE.id}"]
""",
        channels=StaticChannelDirectory({GUILD: {"channel": "Discovered room"}}, threads={}),
    )
    records = FileStatementRecord(policy)
    grants = FileGrantStore(policy)
    topology = FileTopologySource(policy)
    authority = AuthorityService(
        FileBindingStore(Persons(by_person={}, index={})), records, grants, topology,
    )
    listed = MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS}  # a grant alone gives that one
    for workspace in ("home", "work"):
        for kind, actions in (
            (ScopeKind.WORKSPACE, (*listed, Action.SPEAK, Action.VIEW)),
            (ScopeKind.UNIT, listed),
        ):
            for action in actions:
                result = await authority.check(
                    scope=Scope(kind, workspace), person_id=ADMIN.id, permit=action,
                )
                assert result.verdict is CheckVerdict.ALLOWED
            assert not (await authority.check(scope=Scope(kind, workspace), person_id=ADMIN.id,
                                              permit=Action.MANAGE_ROOMS)).allowed
    assert (await authority.check(scope=PRIMARY, person_id=ADMIN.id, permit=Action.DIRECT)).allowed
    rooms = policy.rooms()
    assert any(room.discovered for room in rooms)
    for room in rooms:
        scope = Scope(ScopeKind.ROOM, room_scope_id(room.platform, room.primary_id))
        for action in (Action.SPEAK, Action.VIEW):
            assert (await authority.check(scope=scope, person_id=ADMIN.id, permit=action)).allowed
    alias = Scope(ScopeKind.ROOM, room_scope_id("signal", ALIAS))
    assert (await authority.check(scope=alias, person_id=ADMIN.id, permit=Action.SPEAK)).allowed
    missing = Scope(ScopeKind.ROOM, room_scope_id("signal", "unknown-room"))
    assert (await authority.check(scope=missing, person_id=ADMIN.id, permit=Action.SPEAK)
            ).verdict is CheckVerdict.UNKNOWN_SCOPE
    for action in MANAGEMENT_ACTIONS:
        question = ask(ADMIN, action, direct_room(ADMIN))
        assert file_verdict(policy.registry, policy.statements, question) is Verdict.DENIED
    question = ask(ADMIN, Action.SPEAK, direct_room(PRIVATE))
    assert file_verdict(policy.registry, policy.statements, question) is Verdict.DENIED
    room_addr = await topology.address_of(SCOPE)
    assert room_addr is not None
    assert (await records.change(
        add=(Statement(MEMBER, Action.SPEAK, room_addr, Effect.ALLOW, authored()),),
        operation_id="op-denied",
    )).status is OutcomeStatus.DENIED
    assert (await records.clear_blocks()).status is OutcomeStatus.DENIED
    assert (await grants.rebuild(policy.registry, policy.statements)).status is OutcomeStatus.DENIED


async def test_a_private_listing_gets_a_direct_room_in_the_primary_unit(tmp_path):
    policy = _policy(tmp_path, POLICY + f'\n[dm]\npersons = ["{PRIVATE.id}"]\n')
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    assert (await access.check(scope=PRIMARY, person_id=PRIVATE.id, permit="direct")).allowed
    assert not (await access.check(scope=SCOPE, person_id=PRIVATE.id, permit="speak")).allowed
    address = direct_room(PRIVATE)
    held = policy.registry.lookup(address)
    assert held is not None and held.parent == policy.registry.primary_unit()
    assert policy.registry.direct_room_identity(address) == PRIVATE
    question = ask(PRIVATE, Action.SPEAK, address)
    assert file_verdict(policy.registry, policy.statements, question) is Verdict.ALLOWED
    assert (await access.check(scope=SCOPE, person_id=MEMBER.id, permit="speak")).allowed


@pytest.fixture
def suspended_files(tmp_path):
    policy = _policy(tmp_path, POLICY.replace(f'persons = ["{MEMBER.id}"]', 'persons = "*"'))
    path = tmp_path / "identity.toml"
    path.write_text(f"""
[persons.{MEMBER.id}]
name = "Suspended person"
former_person_ids = ["former-a"]
suspended = true
[[persons.{MEMBER.id}.signal]]
phone = "{PHONE_A}"

[persons.{PRIVATE.id}]
name = "Active person"
[[persons.{PRIVATE.id}.signal]]
phone = "{PHONE_B}"
""")
    persons = load_persons(path)
    return persons, policy


async def test_a_suspended_identity_is_refused_even_where_anyone_is_listed(suspended_files):
    persons, policy = suspended_files
    access = IdentityAccess.for_files(persons, policy)
    authority = AuthorityService(
        FileBindingStore(persons), FileStatementRecord(policy),
        FileGrantStore(policy), FileTopologySource(policy),
    )
    bound = await access.resolve_account("signal", PHONE_A)
    assert bound is not None and bound.person_id == MEMBER.id

    for reader in (access, authority):
        assert (await reader.check(scope=SCOPE, person_id=PRIVATE.id, permit="speak")).allowed
        for person_id in (bound.person_id, "former-a"):
            assert (await reader.check(
                scope=SCOPE, person_id=person_id, permit="speak",
            )).verdict is CheckVerdict.DENIED
    for sender, allowed in ((bound.person_id, False), ("former-a", False), (None, True)):
        result = await access.permitted(platform="signal", conversation_id=ROOM, person_id=sender)
        assert result.allowed is allowed


async def test_a_suspended_identity_is_reported_and_left_off_the_rosters(suspended_files):
    persons, policy = suspended_files
    access = IdentityAccess.for_files(persons, policy)
    bindings = FileBindingStore(persons)
    for reader in (access, bindings):
        person = await reader.person("former-a")
        assert person is not None and person.lifecycle is PersonLifecycle.SUSPENDED
        assert await reader.person_lifecycle("former-a") is PersonLifecycle.SUSPENDED
        assert await reader.person_lifecycle(PRIVATE.id) is PersonLifecycle.ACTIVE
    assert [p.person_id for p in await access.person_refs()] == [PRIVATE.id]
    assert [p.person_id for p in await bindings.persons()] == [PRIVATE.id]
    assert persons.direct_addresses("signal") == {PHONE_B}
    assert await access.direct_addresses("signal") == {PHONE_B}
    assert not await access.dm_address_allowed("signal", PHONE_A)
    assert await access.dm_address_allowed("signal", PHONE_B)


@pytest.mark.parametrize(("suffix", "entry"), [
    ('[dm]\npersons = "*"', "dm.persons"),
    ('[dm]\npersons = ["*"]', "dm.persons"),
    ('[admin]\npersons = "*"', "admin.persons"),
    ('[admin]\npersons = ["*"]', "admin.persons"),
    ('[dm]\nperson = ["person-a"]', "dm.person"),
    ('[admin]\npersnos = ["person-a"]', "admin.persnos"),
    ('[dm]\npersons = [""]', "dm.persons"),
    ('[admin]\npersons = [" person-a"]', "admin.persons"),
    ('[[conversations]]\nplatform = "signal"\nid = "test-two"\n'
     'label = "Extra room"\npersons = ["person-a "]', "conversations.2.persons"),
])
def test_the_file_refuses_what_listings_cannot_hold(tmp_path, suffix, entry):
    with pytest.raises(PolicyError, match=entry.replace(".", r"\.")):
        _policy(tmp_path, POLICY + "\n" + suffix + "\n")


async def test_a_room_user_is_not_allowed_direct(tmp_path):
    policy = _policy(tmp_path)
    authority = AuthorityService(
        FileBindingStore(Persons(by_person={}, index={})),
        FileStatementRecord(policy), FileGrantStore(policy), FileTopologySource(policy),
    )
    assert (await authority.check(scope=SCOPE, person_id=MEMBER.id, permit=Action.SPEAK)).allowed
    assert (await authority.check(scope=PRIMARY, person_id=MEMBER.id, permit=Action.DIRECT)
            ).verdict is CheckVerdict.DENIED
    question = ask(MEMBER, Action.SPEAK, direct_room(MEMBER))
    assert file_verdict(policy.registry, policy.statements, question) is Verdict.DENIED


async def test_an_unresolved_sender_needs_anyone(tmp_path):
    policy = _policy(tmp_path)
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    assert (await access.permitted(
        platform="signal", conversation_id=ROOM, person_id=None,
    )).verdict is CheckVerdict.DENIED
    path = POLICY.replace(f'persons = ["{MEMBER.id}"]', 'persons = "*"')
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), _policy(tmp_path, path))
    assert (await access.permitted(
        platform="signal", conversation_id=ROOM, person_id=None,
    )).verdict is CheckVerdict.ALLOWED
    assert not (await access.permitted(
        platform="signal", conversation_id=ROOM, person_id=None, permit="manage_grants",
    )).allowed


async def test_file_permitted_keeps_platform_and_room_addresses_separate(tmp_path):
    policy = _policy(
        tmp_path, channels=StaticChannelDirectory({GUILD: {"channel": "Room"}}, threads={}),
    )
    access = IdentityAccess.for_files(Persons(by_person={}, index={}), policy)
    assert (await access.permitted(
        platform="discord", conversation_id=f"{GUILD}/channel", person_id=MEMBER.id,
    )).verdict is CheckVerdict.ALLOWED
    for platform, conversation_id in ((f"discord/{GUILD}", "channel"), ("discord", "")):
        assert (await access.permitted(
            platform=platform, conversation_id=conversation_id, person_id=MEMBER.id,
        )).verdict is CheckVerdict.UNKNOWN_SCOPE
