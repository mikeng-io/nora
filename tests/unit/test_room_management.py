"""The room command and tool share one authenticated management invocation.

These cases cover actor custody, revocation at commit, unavailable access
and replay of a recorded effect after redelivery.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OperationJournalState,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
    unavailable,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import EditTarget, NormalizedMessage, Quote, Touch
from nora.obs.metrics import Metrics
from nora.people import (
    Clarify,
    RoomManagement,
    RoomRequest,
    is_room_command,
    parse_room_command,
)
from nora.people.adapters.tools import _make_member_update
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

WS_ID = "ws-main"
UNIT_ID = "unit-a"
CONV = "conv-1"
ROOM_ID = room_scope_id("signal", CONV)
ROOM = Scope(ScopeKind.ROOM, ROOM_ID)
ROOM_ADDR = ResourceAddress(ResourceKind.GROUP_ROOM, ROOM_ID)
UNIT = Scope(ScopeKind.UNIT, UNIT_ID)
UNIT_ADDR = ResourceAddress(ResourceKind.UNIT, UNIT_ID)

OP_ID = "+85290000101"
OP_PERSON = "person_op"
TARGET_ID = "+85290000102"
TARGET_PERSON = "person_target"
ALICE_PERSON = "person_alice"
ALICE_ID = "+85290000103"


def _message(
    body: str,
    *,
    sender: str = OP_ID,
    mentions: frozenset[str] = frozenset(),
    edit_of: EditTarget | None = None,
    touch: Touch | None = None,
    quote: Quote | None = None,
    message_id: str = "",
    timestamp: int = 1_700_000_000_000,
    conversation_id: str = CONV,
) -> NormalizedMessage:
    return NormalizedMessage(
        platform="signal",
        conversation_id=conversation_id,
        conversation_type="group",
        sender_id=sender,
        sender_name=None,
        timestamp=timestamp,
        body=body,
        raw={},
        mentions=mentions,
        quote=quote,
        message_id=message_id,
        edit_of=edit_of,
        touch=touch,
    )


def _services(
    bindings: FakeBindingStore | None = None,
    registry: FakeIdentityRegistry | None = None,
) -> tuple[
    FakeBindingStore,
    FakeStatementRecord,
    FakeTopologySource,
    FakeIdentityRegistry,
    ManagedServices,
]:
    bindings = bindings or FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={ROOM_ID: (UNIT_ID, False)},
        units={UNIT_ID: WS_ID},
        workspaces={WS_ID},
    )
    registry = registry or FakeIdentityRegistry()
    services = ManagedServices(
        bindings, statements, grants, topology, registry, FakeLinkRequests()
    )
    return bindings, statements, topology, registry, services


async def _person(
    bindings: FakeBindingStore,
    registry: FakeIdentityRegistry,
    person_id: str,
    phone: str,
    *,
    member: bool = False,
    display_name: str = "",
) -> None:
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=f"acct-{person_id}",
            person_id=person_id,
            platform="signal",
            identifiers=frozenset(
                {Identifier(platform="signal", kind="phone", value=phone)}
            ),
            state=AccountState.BOUND,
        ),
        membership=(
            ManagedMembership(
                person_id=person_id, scope=ROOM,
                state=MembershipState.MEMBER, source="registration",
            )
            if member
            else None
        ),
    )
    registry.identities[person_id] = {
        "id": f"kratos-{person_id}", "state": "active", "traits": {},
    }


async def _operator(
    bindings: FakeBindingStore,
    statements: FakeStatementRecord,
    registry: FakeIdentityRegistry,
    services: ManagedServices,
    *,
    actions: tuple[Action, ...] = (Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS),
    resource: ResourceAddress = ROOM_ADDR,
) -> None:
    if await bindings.person(OP_PERSON) is None:
        await _person(bindings, registry, OP_PERSON, OP_ID)
    assert (
        await statements.change(
            add=tuple(
                Statement(Identity(OP_PERSON), action, resource, Effect.ALLOW, authored())
                for action in actions
            ),
            operation_id=f"seed-op-{resource.key}",
        )
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE


async def _can_speak(services: ManagedServices, person_id: str) -> bool:
    return (
        await services.authority.check(scope=ROOM, person_id=person_id, permit=Action.SPEAK)
    ).allowed


async def _member_phone(bindings: FakeBindingStore, person_id: str) -> bool:
    return any(
        m.person_id == person_id and m.state is MembershipState.MEMBER
        for m in await bindings.members_of(ROOM)
    )


# -- command surface ----------------------------------------------------


def test_a_fresh_room_command_is_detected_and_parsed():
    message = _message("!!!member add @alice")
    assert is_room_command(message)
    request = parse_room_command(message)
    assert request == RoomRequest(
        kind="add", reference="alice", reference_kind="name"
    )


def test_only_the_messages_own_fresh_body_can_be_a_command():
    assert not is_room_command(_message("thanks for the help"))
    assert not is_room_command(_message("!!!link approve whatever"))
    # An edit carrying `!!!member` text is not a fresh instruction; a
    # reaction is not a message at all; a quote is metadata, never body.
    edited = _message("!!!member add", edit_of=EditTarget(sent_ts=5))
    touched = _message(
        "",
        touch=Touch(
            kind="reaction", target=EditTarget(sent_ts=5), emoji="👍"
        ),
    )
    quoted = _message(
        "sounds good",
        quote=Quote(
            author_id="+85290000104", text="!!!member remove", quoted_ts=3
        ),
    )
    for message in (edited, touched, quoted):
        assert not is_room_command(message)
        assert parse_room_command(message) is None


def test_malformed_command_replies_with_usage_and_effects_nothing():
    assert parse_room_command(_message("!!!member")) == (
        "try `!!!member register <account or @who>` to register one account, "
        "or `!!!member add @who` / `!!!member remove @who` for room membership"
    )
    assert isinstance(
        parse_room_command(_message("!!!member fire @who")), str
    )


def test_the_request_type_carries_no_actor_scope_or_credential_field():
    # The intent both entries submit is the three resolution fields —
    # anything authority-relevant comes off the verified message itself.
    assert set(RoomRequest.__dataclass_fields__) == {
        "kind", "reference", "reference_kind",
    }


# -- the happy paths ------------------------------------------------------


async def test_register_mentions_one_unbound_account_without_granting_access():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="register"),
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    reply = management.render(outcome)
    assert "member of this room" not in reply
    assert "don't have access" in reply
    bound = await bindings.resolve("signal", TARGET_ID)
    assert bound is not None
    assert bound.person_id != OP_PERSON  # a new independent person
    assert await _member_phone(bindings, bound.person_id)
    assert not await _can_speak(services, bound.person_id)
    assert registry.identities[bound.person_id]["state"] == "active"


async def test_same_phone_on_two_platforms_registers_independent_people():
    bindings, statements, topology, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    other_room = Scope(ScopeKind.ROOM, room_scope_id("whatsapp", CONV))
    topology.rooms[other_room.id] = (UNIT_ID, False)
    await _operator(
        bindings,
        statements,
        registry,
        services,
        actions=(Action.MANAGE_MEMBERS,),
        resource=ResourceAddress(ResourceKind.GROUP_ROOM, other_room.id),
    )
    operator = await bindings.person(OP_PERSON)
    assert operator is not None
    await bindings.register(
        person=operator,
        account=ManagedAccount(
            account_id="acct-operator-whatsapp", person_id=OP_PERSON,
            platform="whatsapp", state=AccountState.BOUND,
            identifiers=frozenset({Identifier("whatsapp", "phone", OP_ID)}),
        ),
    )
    management = RoomManagement(services)
    people = []
    for platform in ("signal", "whatsapp"):
        outcome = await management.invoke(
            replace(_message("!!!member register", mentions=frozenset({TARGET_ID})),
                    platform=platform),
            RoomRequest(kind="register"),
        )
        assert outcome.status is OutcomeStatus.COMPLETE, (platform, outcome)
        account = await bindings.resolve(platform, TARGET_ID)
        assert account is not None
        assert account.identifiers == frozenset({Identifier(platform, "phone", TARGET_ID)})
        people.append(account.person_id)
    assert len(set(people)) == 2
    assert OP_PERSON not in people


async def test_add_and_remove_grant_and_revoke_room_speak_and_view():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)
    add = await management.invoke(
        _message("!!!member add", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="add"),
    )
    assert add.status is OutcomeStatus.COMPLETE
    assert await _can_speak(services, TARGET_PERSON)
    assert (
        await services.authority.check(scope=ROOM, person_id=TARGET_PERSON, permit=Action.VIEW)
    ).allowed
    named = await services.access.room_refs("signal", ROOM.id.partition("/")[2])
    assert TARGET_PERSON in {ref.person_id for ref in named}
    remove = await management.invoke(
        _message(
            "!!!member remove",
            mentions=frozenset({TARGET_ID}),
            timestamp=1_700_000_001_000,
        ),
        RoomRequest(kind="remove"),
    )
    assert remove.status is OutcomeStatus.COMPLETE
    assert management.render(remove) == "done"
    assert not await _can_speak(services, TARGET_PERSON)
    named = await services.access.room_refs("signal", ROOM.id.partition("/")[2])
    assert TARGET_PERSON not in {ref.person_id for ref in named}


async def test_remove_reports_still_allowed_when_another_statement_grants_speak():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    assert (
        await statements.change(
            add=(
                Statement(
                    Identity(TARGET_PERSON), Action.SPEAK, UNIT_ADDR, Effect.ALLOW, authored()
                ),
                Statement(
                    Identity(TARGET_PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()
                ),
                Statement(
                    Identity(TARGET_PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()
                ),
            ),
            operation_id="seed-unit-and-room",
        )
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    management = RoomManagement(services)
    remove = await management.invoke(
        _message("!!!member remove", mentions=frozenset({TARGET_ID}), message_id="m-rem"),
        RoomRequest(kind="remove"),
    )
    assert remove.status is OutcomeStatus.COMPLETE
    assert remove.detail == "still-allowed"
    reply = management.render(remove)
    assert reply != "done"
    assert "still speak" in reply


async def test_add_requires_manage_grants_not_manage_members():
    bindings, statements, _, registry, services = _services()
    await _operator(
        bindings, statements, registry, services, actions=(Action.MANAGE_MEMBERS,)
    )
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member add", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="add"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operator-not-authorized"
    assert not await _can_speak(services, TARGET_PERSON)


async def test_a_redelivered_message_never_applies_twice():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)
    # Membership ops replay through the journal: the message key pins the
    # operation id, so a platform redelivery answers `replayed` and adds
    # nothing.
    add_message = _message(
        "!!!member add",
        mentions=frozenset({TARGET_ID}),
        message_id="m-1",
    )
    first = await management.invoke(add_message, RoomRequest(kind="add"))
    again = await management.invoke(add_message, RoomRequest(kind="add"))
    assert first.status is OutcomeStatus.COMPLETE
    assert again.status is OutcomeStatus.COMPLETE
    assert again.detail in ("replayed", "already-observed")
    # A redelivered register replays its journaled effect — the recorded
    # result, never a second person.
    register_message = _message(
        "!!!member register",
        mentions=frozenset({ALICE_ID}),
        message_id="m-2",
    )
    first = await management.invoke(
        register_message, RoomRequest(kind="register")
    )
    again = await management.invoke(
        register_message, RoomRequest(kind="register")
    )
    assert first.status is OutcomeStatus.COMPLETE
    assert again.status is OutcomeStatus.COMPLETE
    assert again.detail == "replayed"
    assert len(bindings.people) == 3


class _EnsuresDown(FakeIdentityRegistry):
    """`ensure_identity` answers unavailable while `identity_state` still
    works — a Kratos write outage that does not block the sender's own
    session check (the registry's full `down` would fail that first)."""

    def __init__(self) -> None:
        super().__init__()
        self.ensures_down = False

    async def ensure_identity(self, **kwargs):
        if self.ensures_down:
            return unavailable("down"), None
        return await super().ensure_identity(**kwargs)


async def test_an_interrupted_register_redelivery_resumes_the_recorded_effect():
    """The same message retried after a Kratos outage finishes only the
    steps the journal still owes — the binding it wrote stands, the owed
    Kratos correlation completes, and a third delivery replays."""
    bindings, statements, _, registry, services = _services(
        registry=_EnsuresDown()
    )
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    message = _message(
        "!!!member register",
        mentions=frozenset({TARGET_ID}),
        message_id="m-1",
    )
    registry.ensures_down = True
    interrupted = await management.invoke(message, RoomRequest(kind="register"))
    # The binding committed before Kratos refused — the caller hears the
    # partial write named, not a clean outage.
    assert interrupted.status is OutcomeStatus.INCOMPLETE
    record = await bindings.operation("room:signal:conv-1:m-1")
    assert record is not None
    assert record.state is OperationJournalState.INCOMPLETE
    assert record.steps["binding"] == "done"
    assert record.steps["kratos"] == "pending"
    bound = await bindings.resolve("signal", TARGET_ID)
    assert bound is not None
    registry.ensures_down = False
    resumed = await management.invoke(message, RoomRequest(kind="register"))
    assert resumed.status is OutcomeStatus.COMPLETE
    again = await management.invoke(message, RoomRequest(kind="register"))
    assert again.status is OutcomeStatus.COMPLETE
    assert again.detail == "replayed"
    assert len(bindings.people) == 2
    assert len(bindings.accounts) == 2
    person = await bindings.person(bound.person_id)
    assert person is not None and person.kratos_identity_id
    assert await _member_phone(bindings, bound.person_id)


async def test_a_conflicting_redelivery_under_the_same_message_key_refuses():
    """One message key is bound to one effect: a different account under
    the same message_id is a conflict, never a second registration."""
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    first = await management.invoke(
        _message("!!!member register", mentions=frozenset({ALICE_ID}),
                 message_id="m-1"),
        RoomRequest(kind="register"),
    )
    assert first.status is OutcomeStatus.COMPLETE
    # An unbound account under a journaled-different effect: conflict.
    conflict = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID}),
                 message_id="m-1"),
        RoomRequest(kind="register"),
    )
    assert conflict.status is OutcomeStatus.DENIED
    assert conflict.detail == "operation-conflict"
    assert await bindings.resolve("signal", TARGET_ID) is None
    # And a bound account named by a different journaled effect — same answer.
    second = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID}),
                 message_id="m-2"),
        RoomRequest(kind="register"),
    )
    assert second.status is OutcomeStatus.COMPLETE
    swapped = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID}),
                 message_id="m-1"),
        RoomRequest(kind="register"),
    )
    assert swapped.status is OutcomeStatus.DENIED
    assert swapped.detail == "operation-conflict"
    assert len(bindings.people) == 3


async def test_a_revoked_operator_cannot_resume_through_the_journal():
    """A revoked delegation refuses the retry BEFORE the journal is
    consulted — a journaled effect is never present authority. With the
    grant restored, the same message finishes what it owes."""
    bindings, statements, _, registry, services = _services(
        registry=_EnsuresDown()
    )
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    message = _message(
        "!!!member register",
        mentions=frozenset({TARGET_ID}),
        message_id="m-1",
    )
    registry.ensures_down = True
    interrupted = await management.invoke(message, RoomRequest(kind="register"))
    assert interrupted.status is OutcomeStatus.INCOMPLETE
    registry.ensures_down = False
    op_manage = Statement(
        Identity(OP_PERSON), Action.MANAGE_MEMBERS, ROOM_ADDR, Effect.ALLOW, authored()
    )
    assert (
        await statements.change(release=(op_manage,), operation_id="revoke-op")
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    refused = await management.invoke(message, RoomRequest(kind="register"))
    assert refused.status is OutcomeStatus.DENIED
    assert refused.detail == "operator-not-authorized"
    record = await bindings.operation("room:signal:conv-1:m-1")
    assert record is not None
    assert record.state is OperationJournalState.INCOMPLETE
    bound = await bindings.resolve("signal", TARGET_ID)
    assert bound is not None
    person = await bindings.person(bound.person_id)
    assert person is not None and person.kratos_identity_id is None
    assert (
        await statements.change(add=(op_manage,), operation_id="restore-op")
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    resumed = await management.invoke(message, RoomRequest(kind="register"))
    assert resumed.status is OutcomeStatus.COMPLETE


# -- authority: nobody but the verified sender can act --------------------


async def test_an_unregistered_sender_cannot_invoke():
    _, _, _, _, services = _services()
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member add", sender="+85290000105"),
        RoomRequest(kind="add"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "sender-unregistered"


async def test_a_member_without_the_permit_is_denied_not_guessed_at():
    bindings, _, _, registry, services = _services()
    # Target person IS a permitted operator's relative; the sender is a
    # plain member — the request's content never confers the sender's
    # authority.
    await _person(bindings, registry, OP_PERSON, OP_ID)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member add", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="add"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operator-not-authorized"
    assert not await _can_speak(services, TARGET_PERSON)


async def test_revocation_between_messages_refuses_at_commitment():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)
    assert (
        await management.invoke(
            _message("!!!member add", mentions=frozenset({TARGET_ID})),
            RoomRequest(kind="add"),
        )
    ).status is OutcomeStatus.COMPLETE
    op_grants = Statement(
        Identity(OP_PERSON), Action.MANAGE_GRANTS, ROOM_ADDR, Effect.ALLOW, authored()
    )
    assert (
        await statements.change(release=(op_grants,), operation_id="revoke-op")
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    outcome = await management.invoke(
        _message(
            "!!!member remove",
            mentions=frozenset({TARGET_ID}),
            timestamp=1_700_000_001_000,
        ),
        RoomRequest(kind="remove"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "operator-not-authorized"
    assert await _can_speak(services, TARGET_PERSON)


async def test_a_suspended_sender_denies_at_the_gate():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    bindings.people[OP_PERSON] = ManagedPerson(
        person_id=OP_PERSON,
        lifecycle=PersonLifecycle.SUSPENDED,
        revision=bindings.people[OP_PERSON].revision,
    )
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member register", mentions=frozenset({TARGET_ID})),
        RoomRequest(kind="register"),
    )
    assert outcome.status is OutcomeStatus.DENIED


async def test_an_edited_or_touched_command_is_refused_before_any_effect():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    for message in (
        _message("!!!member add", edit_of=EditTarget(sent_ts=5)),
        _message(
            "!!!member add",
            touch=Touch(
                kind="reaction", target=EditTarget(sent_ts=5), emoji="👍"
            ),
        ),
    ):
        outcome = await management.invoke(
            message, RoomRequest(kind="add")
        )
        assert outcome.status is OutcomeStatus.DENIED
        assert outcome.detail == "not-a-fresh-message"


async def test_a_quoted_or_forged_instruction_reaches_the_invocation_and_writes_nothing():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    await _person(bindings, registry, ALICE_PERSON, ALICE_ID)
    management = RoomManagement(services)

    added = await management.invoke(
        _message(
            "!!!member add",
            mentions=frozenset({TARGET_ID}),
            message_id="m-setup",
        ),
        RoomRequest(kind="add"),
    )
    assert added.status is OutcomeStatus.COMPLETE
    assert await _can_speak(services, TARGET_PERSON)

    quoted = _message(
        "sounds good",
        quote=Quote(
            author_id=OP_ID, text=f"!!!member remove @{TARGET_ID}",
            quoted_ts=3,
        ),
        message_id="m-quoted",
    )
    assert management.parse(quoted) is None
    tool = await _tool(_tool_deps(management, quoted), action="remove")
    assert tool["status"] in ("ambiguous", "nothing_found")

    outcomes = {}
    for key, message in {
        "m-edit": _message(
            "!!!member remove",
            mentions=frozenset({TARGET_ID}),
            edit_of=EditTarget(sent_ts=5),
            message_id="m-edit",
        ),
        "m-forged": _message(
            "!!!member remove",
            sender=ALICE_ID,
            mentions=frozenset({TARGET_ID}),
            message_id="m-forged",
        ),
    }.items():
        outcomes[key] = await management.invoke(
            message, RoomRequest(kind="remove")
        )

    assert await _can_speak(services, TARGET_PERSON)
    for key in ("m-quoted", "m-edit", "m-forged"):
        assert await bindings.operation(f"room:signal:conv-1:{key}") is None
    assert outcomes["m-edit"].status is OutcomeStatus.DENIED
    assert outcomes["m-edit"].detail == "not-a-fresh-message"
    assert outcomes["m-forged"].status is OutcomeStatus.DENIED
    assert outcomes["m-forged"].detail == "operator-not-authorized"

    control = await management.invoke(
        _message(
            "!!!member remove",
            mentions=frozenset({TARGET_ID}),
            message_id="m-real",
        ),
        RoomRequest(kind="remove"),
    )
    assert control.status is OutcomeStatus.COMPLETE
    assert not await _can_speak(services, TARGET_PERSON)


async def test_a_consequential_command_without_a_target_asks_instead_of_guessing():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    management = RoomManagement(services)

    added = await management.invoke(
        _message(
            "!!!member add",
            mentions=frozenset({TARGET_ID}),
            message_id="m-setup",
        ),
        RoomRequest(kind="add"),
    )
    assert added.status is OutcomeStatus.COMPLETE

    message = _message("!!!member remove", message_id="m-bare")
    request = management.parse(message)
    assert request == RoomRequest(kind="remove")
    result = await management.invoke(message, request)
    assert isinstance(result, Clarify)
    assert result.status == "nothing_found"

    assert await _can_speak(services, TARGET_PERSON)
    assert await bindings.operation("room:signal:conv-1:m-bare") is None

    named = _message(
        "!!!member remove",
        mentions=frozenset({TARGET_ID}),
        message_id="m-named",
    )
    control = await management.invoke(named, management.parse(named))
    assert control.status is OutcomeStatus.COMPLETE
    assert not await _can_speak(services, TARGET_PERSON)


# -- scope and targets ----------------------------------------------------


async def test_a_room_the_topology_does_not_know_is_denied():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member add", conversation_id="conv-elsewhere"),
        RoomRequest(kind="add"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "unknown-scope"


async def test_an_ambiguous_mention_asks_instead_of_choosing():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(bindings, registry, TARGET_PERSON, TARGET_ID)
    await _person(bindings, registry, ALICE_PERSON, ALICE_ID)
    management = RoomManagement(services)
    result = await management.invoke(
        _message(
            "!!!member remove",
            mentions=frozenset({TARGET_ID, ALICE_ID}),
        ),
        RoomRequest(kind="remove"),
    )
    assert isinstance(result, Clarify)
    assert result.status == "ambiguous"


async def test_an_unresolvable_reference_is_nothing_found_not_a_guess():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    result = await management.invoke(
        _message("!!!member add nobody-here"),
        RoomRequest(
            kind="add", reference="nobody-here", reference_kind="name"
        ),
    )
    assert isinstance(result, Clarify)
    assert result.status == "nothing_found"


async def test_a_room_member_can_be_named_for_membership():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    await _person(
        bindings, registry, ALICE_PERSON, ALICE_ID,
        display_name="Alice",
    )
    await bindings.set_membership(
        person_id=ALICE_PERSON, scope=ROOM, member=True, source="delegation"
    )
    assert (
        await statements.change(
            add=(
                Statement(
                    Identity(ALICE_PERSON), Action.SPEAK, ROOM_ADDR, Effect.ALLOW, authored()
                ),
                Statement(
                    Identity(ALICE_PERSON), Action.VIEW, ROOM_ADDR, Effect.ALLOW, authored()
                ),
            ),
            operation_id="seed-alice",
        )
    ).status is OutcomeStatus.COMPLETE
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member remove alice"),
        RoomRequest(kind="remove", reference="alice", reference_kind="name"),
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert not await _can_speak(services, ALICE_PERSON)


async def test_an_already_bound_account_cannot_register_again():
    bindings, statements, _, registry, services = _services()
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    outcome = await management.invoke(
        _message("!!!member register", mentions=frozenset({OP_ID})),
        RoomRequest(kind="register"),
    )
    assert outcome.status is OutcomeStatus.DENIED
    assert outcome.detail == "account-already-registered"
    assert len(bindings.people) == 1


# -- failure honesty ------------------------------------------------------


class _LostCorrelationResponse(FakeBindingStore):
    async def correlate_kratos(self, *, person_id, kratos_identity_id):
        await super().correlate_kratos(
            person_id=person_id, kratos_identity_id=kratos_identity_id
        )
        raise ConnectionError("generated response lost after correlation")


async def test_a_lost_registration_response_does_not_claim_nothing_applied():
    bindings, statements, _, registry, services = _services(_LostCorrelationResponse())
    await _operator(bindings, statements, registry, services)
    management = RoomManagement(services)
    result = await _tool(
        _tool_deps(management, _message(
            "please register", mentions=frozenset({TARGET_ID})
        )), action="register",
    )
    bound = await bindings.resolve("signal", TARGET_ID)
    assert bound is not None and await _member_phone(bindings, bound.person_id)
    person = await bindings.person(bound.person_id)
    assert person is not None and person.kratos_identity_id
    # Steps the journal marks done committed before the response was lost —
    # the tool's `partial` axis names exactly that, never a clean outage.
    assert result["status"] == "partial"
    assert "only partly applied" in result["note"]
    assert "nothing applied" not in result["note"]


def _tool_deps(management, message) -> SimpleNamespace:
    return SimpleNamespace(
        metrics=Metrics(), room_management=management, message=message
    )


async def _tool(deps, **kwargs):
    spec_fn = _make_member_update(deps)
    return await spec_fn(**kwargs)
