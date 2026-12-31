"""Access statements in Postgres, answered from there, through the services as Nora builds them.

Covers grant/deny/revoke, multi-source holds and roster departure, space grants and room aliases,
changes that are in force everywhere at once or not at all, and removed-room tolerance.
"""

from __future__ import annotations

import time
from uuid import uuid4

import aiohttp

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import ANYONE, Action, Effect, Identity
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccessQuestion,
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    room_scope_id,
)
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Delegation,
    Operation,
    RosterSync,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people.app.managed import ManagedServices
from nora.people.wire import managed_services
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy

GUILD = "100000000000000777"
CHANNEL = "chan-discovered"
UNIT = Scope(ScopeKind.UNIT, "family")
ROOM_PRIMARY = Scope(ScopeKind.ROOM, room_scope_id("signal", "primary-room"))
ROOM_ALIAS = Scope(ScopeKind.ROOM, room_scope_id("signal", "legacy-room"))
ROOM_REMOVABLE = Scope(ScopeKind.ROOM, room_scope_id("signal", "removable-room"))
SPACE = Scope(ScopeKind.SPACE, room_scope_id("discord", GUILD))
DISCOVERED_ROOM = Scope(ScopeKind.ROOM, room_scope_id("discord", f"{GUILD}/{CHANNEL}"))

INSTALLER = Actor(ActorKind.INSTALLATION, person_id="installer")
OPERATOR = Actor(ActorKind.OPERATOR, person_id="operator", scope=UNIT)
BRIDGE = Actor(ActorKind.SERVICE, service_id="generated-bridge", sources=frozenset({"signal"}))

POLICY_TOML = f"""\
default = "deny"

[units.family]
primary = true

[[conversations]]
platform = "signal"
id = "primary-room"
also_ids = ["legacy-room"]
unit = "family"
label = "Primary Room"
persons = []

[[conversations]]
platform = "signal"
id = "removable-room"
unit = "family"
label = "Removable Room"
persons = []

[[conversations]]
platform = "discord"
guild = "{GUILD}"
unit = "family"
label = "Family Server"
persons = []
"""


def _load_policy(tmp_path, body=POLICY_TOML):
    path = tmp_path / "policy.toml"
    path.write_text(body)
    channels = StaticChannelDirectory({GUILD: {CHANNEL: "General"}}, threads={})
    return load_policy(path, channels=channels)


async def _register_person(
    bindings: SqlBindingStore, person_id: str, *, room_member: Scope | None = None
) -> Identifier:
    ident = Identifier("signal", "uuid", f"gen-signal-{person_id}")
    outcome = await bindings.register(
        person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=person_id),
        account=ManagedAccount(
            str(uuid4()), person_id, "signal", frozenset({ident}), AccountState.BOUND,
        ),
        membership=(
            ManagedMembership(person_id, room_member, MembershipState.MEMBER, "test")
            if room_member is not None
            else None
        ),
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    return ident


async def _bootstrap_operator(services: ManagedServices) -> None:
    await _register_person(services.bindings, "operator")
    outcome = await services.authority.apply(
        Operation(
            operation_id="op-bootstrap-operator",
            kind="delegate",
            actor=INSTALLER,
            target=Target(TargetKind.SCOPE, scope=UNIT),
            payload=Delegation(
                subject=Identity("operator"),
                actions=frozenset({Action.MANAGE_GRANTS}),
            ),
            observed_revisions={"authority": "0"},
        )
    )
    assert outcome.status is OutcomeStatus.COMPLETE


def _access_op(
    op_id: str,
    *,
    kind: str,
    scope: Scope,
    person_id: str | None,
    actions: frozenset[Action],
    effect: Effect = Effect.ALLOW,
) -> Operation:
    return Operation(
        operation_id=op_id,
        kind=kind,
        actor=OPERATOR,
        target=Target(TargetKind.SCOPE, scope=scope),
        payload=AccessChange(
            effect=effect, subject=ANYONE if person_id is None else Identity(person_id),
            actions=actions),
        observed_revisions={"authority": "0"},
    )


def _sync_op(
    op_id: str, scope: Scope, members: set[Identifier], observed_ms: int
) -> Operation:
    return Operation(
        operation_id=op_id,
        kind="sync_membership",
        actor=BRIDGE,
        target=Target(TargetKind.SCOPE, scope=scope),
        payload=RosterSync(
            members=frozenset(members),
            complete=True,
            collection="generated-group",
            observed_ms=observed_ms,
        ),
        observed_revisions={"authority": "0"},
    )


def _services(engine, session, policy) -> ManagedServices:
    return managed_services(
        managed=ManagedOryConfig(
            kratos_admin_url="http://127.0.0.1:1",
            keto_read_url="http://127.0.0.1:1",
            keto_write_url="http://127.0.0.1:1",
            timeout_seconds=10.0,
        ),
        session=session,
        policy=policy,
        engine=engine,
        credentials={},
    )


async def test_grant_deny_revoke_space_and_room_aliases(
    clean_pg_url, tmp_path,
):
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy)
            try:
                await _bootstrap_operator(services)
                await _register_person(services.bindings, "alice")
                # Grant on the room -> reachable through both its primary id and also_id.
                assert (await services.authority.apply(_access_op(
                    "op-grant-room", kind="grant_access", scope=ROOM_PRIMARY,
                    person_id="alice", actions=frozenset({Action.SPEAK, Action.VIEW}),
                ))).status is OutcomeStatus.COMPLETE
                for scope in (ROOM_PRIMARY, ROOM_ALIAS):
                    assert (await services.authority.check(
                        scope=scope, person_id="alice", permit=Action.SPEAK)).allowed
                    assert (await services.authority.check(
                        scope=scope, person_id="alice", permit=Action.VIEW)).allowed

                # Deny SPEAK on the alias -> overrides the allow on both ids; VIEW stays allowed.
                assert (await services.authority.apply(_access_op(
                    "op-deny-speak", kind="grant_access", scope=ROOM_ALIAS,
                    person_id="alice", actions=frozenset({Action.SPEAK}), effect=Effect.DENY,
                ))).status is OutcomeStatus.COMPLETE
                for scope in (ROOM_PRIMARY, ROOM_ALIAS):
                    assert not (await services.authority.check(
                        scope=scope, person_id="alice", permit=Action.SPEAK)).allowed
                    assert (await services.authority.check(
                        scope=scope, person_id="alice", permit=Action.VIEW)).allowed

                # Revoke the deny -> SPEAK is allowed again; revoke the allow -> denied.
                assert (await services.authority.apply(_access_op(
                    "op-revoke-deny", kind="revoke_access", scope=ROOM_PRIMARY,
                    person_id="alice", actions=frozenset({Action.SPEAK}), effect=Effect.DENY,
                ))).status is OutcomeStatus.COMPLETE
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK)).allowed
                assert (await services.authority.apply(_access_op(
                    "op-revoke-allow", kind="revoke_access", scope=ROOM_ALIAS,
                    person_id="alice", actions=frozenset({Action.SPEAK, Action.VIEW}),
                ))).status is OutcomeStatus.COMPLETE
                for scope in (ROOM_PRIMARY, ROOM_ALIAS):
                    assert not (await services.authority.check(
                        scope=scope, person_id="alice", permit=Action.SPEAK)).allowed

                # Grant on a space reaches its discovered room.
                assert not (await services.authority.check(
                    scope=DISCOVERED_ROOM, person_id="alice", permit=Action.SPEAK)).allowed
                assert (await services.authority.apply(_access_op(
                    "op-grant-space", kind="grant_access", scope=SPACE,
                    person_id="alice", actions=frozenset({Action.SPEAK}),
                ))).status is OutcomeStatus.COMPLETE
                assert (await services.authority.check(
                    scope=DISCOVERED_ROOM, person_id="alice", permit=Action.SPEAK)).allowed
            finally:
                await services.aclose()
    finally:
        await engine.dispose()


async def test_two_sources_roster_departure_and_membership_alone(
    clean_pg_url, tmp_path,
):
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy)
            try:
                await _bootstrap_operator(services)
                id_a = await _register_person(services.bindings, "both_sources")
                id_b = await _register_person(services.bindings, "roster_only")
                await _register_person(
                    services.bindings, "member_only", room_member=ROOM_PRIMARY,
                )
                now = int(time.time() * 1000)

                # Authored allow for `both_sources`, plus roster sync for both A and B.
                assert (await services.authority.apply(_access_op(
                    "op-authored-a", kind="grant_access", scope=ROOM_PRIMARY,
                    person_id="both_sources", actions=frozenset({Action.SPEAK, Action.VIEW}),
                ))).status is OutcomeStatus.COMPLETE
                assert (await services.authority.apply(
                    _sync_op("op-sync-1", ROOM_PRIMARY, {id_a, id_b}, now),
                )).status is OutcomeStatus.COMPLETE
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="both_sources", permit=Action.SPEAK)).allowed
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="roster_only", permit=Action.SPEAK)).allowed
                # Membership alone allows nothing.
                assert not (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="member_only", permit=Action.SPEAK)).allowed

                # Complete roster drops both: `roster_only` loses access, `both_sources` keeps it.
                assert (await services.authority.apply(
                    _sync_op("op-sync-2", ROOM_PRIMARY, set(), now + 1000),
                )).status is OutcomeStatus.COMPLETE
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="both_sources", permit=Action.SPEAK)).allowed
                assert not (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="roster_only", permit=Action.SPEAK)).allowed
            finally:
                await services.aclose()
    finally:
        await engine.dispose()


async def test_statement_on_removed_room_does_not_block_other_statements(
    clean_pg_url, tmp_path, caplog,
):
    policy_before = _load_policy(tmp_path)
    policy_after = _load_policy(
        tmp_path,
        POLICY_TOML.replace(
            '[[conversations]]\nplatform = "signal"\nid = "removable-room"\n'
            'unit = "family"\nlabel = "Removable Room"\npersons = []\n',
            "",
        ),
    )
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            before = _services(engine, session, policy_before)
            try:
                await _bootstrap_operator(before)
                await _register_person(before.bindings, "alice")
                assert (await before.authority.apply(_access_op(
                    "op-removed", kind="grant_access", scope=ROOM_REMOVABLE,
                    person_id="alice", actions=frozenset({Action.SPEAK}),
                ))).status is OutcomeStatus.COMPLETE
                assert (await before.authority.apply(_access_op(
                    "op-kept", kind="grant_access", scope=ROOM_PRIMARY,
                    person_id="alice", actions=frozenset({Action.SPEAK}),
                ))).status is OutcomeStatus.COMPLETE
            finally:
                await before.aclose()

            caplog.clear()
            after = _services(engine, session, policy_after)
            try:
                # What stands on the removed room touches nothing else, and nobody is named for it.
                assert (await after.authority.apply(_access_op(
                    "op-new-view", kind="grant_access", scope=ROOM_PRIMARY,
                    person_id="alice", actions=frozenset({Action.VIEW}),
                ))).status is OutcomeStatus.COMPLETE
                assert (await after.authority.check(
                    scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK)).allowed
                assert (await after.authority.check(
                    scope=ROOM_PRIMARY, person_id="alice", permit=Action.VIEW)).allowed
                assert "alice" not in caplog.text
            finally:
                await after.aclose()
    finally:
        await engine.dispose()


async def _asked(services: ManagedServices, *people: str) -> list[Verdict]:
    """What each may do in the primary room: speak, view."""
    return [answer.verdict for answer in await services.authority.check_many([
        AccessQuestion(ROOM_PRIMARY, who, action)
        for who in people for action in (Action.SPEAK, Action.VIEW)])]


async def test_every_change_is_in_force_with_its_commit_in_every_process(clean_pg_url, tmp_path):
    """Nobody listens at the addresses of the other services: nothing is told to anybody else."""
    policy = _load_policy(tmp_path)
    here, there = create_sql_engine(clean_pg_url), create_sql_engine(clean_pg_url)
    yes, no = Verdict.ALLOWED, Verdict.DENIED
    try:
        async with aiohttp.ClientSession() as session:
            services, other = (_services(one, session, policy) for one in (here, there))
            await _bootstrap_operator(services)
            for person in ("alice", "bob"):
                await _register_person(services.bindings, person)
            both = frozenset({Action.SPEAK, Action.VIEW})

            async def changed(name: str, kind: str, person: str | None, **more) -> None:
                done = await services.authority.apply(_access_op(
                    name, kind=kind, scope=UNIT, person_id=person, **more))
                assert done.status is OutcomeStatus.COMPLETE

            await changed("op-alice", "grant_access", "alice", actions=both)
            assert await _asked(other, "alice", "bob") == [yes, yes, no, no]
            await changed("op-alice-back", "revoke_access", "alice", actions=both)
            assert await _asked(other, "alice", "bob") == [no, no, no, no]

            await changed("op-anyone", "grant_access", None, actions=both)
            await changed("op-bob-denied", "grant_access", "bob",
                          actions=frozenset({Action.SPEAK}), effect=Effect.DENY)
            assert await _asked(other, "alice", "bob") == [yes, yes, no, yes]
            # What anyone may is taken away: nobody waits for it, whoever holds more keeps it.
            await changed("op-bob-views", "grant_access", "bob", actions=frozenset({Action.VIEW}))
            await changed("op-anyone-back", "revoke_access", None, actions=both)
            assert await _asked(other, "alice", "bob") == [no, no, no, yes]
            assert not await services.bindings.incomplete_operations()
    finally:
        await here.dispose()
        await there.dispose()


async def test_a_change_that_fails_on_its_way_leaves_nothing_and_can_be_sent_again(
    clean_pg_url, tmp_path, monkeypatch,
):
    policy, engine = _load_policy(tmp_path), create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy)
            await _bootstrap_operator(services)
            await _register_person(services.bindings, "alice")
            wanted = _access_op("op-view", kind="grant_access", scope=ROOM_PRIMARY,
                                person_id="alice", actions=frozenset({Action.VIEW}))
            before = await services.statements.all_statements()

            async def lost(*_args, **_kw):
                raise ConnectionError("the last write of the change")

            with monkeypatch.context() as broken:
                broken.setattr(SqlBindingStore, "set_membership", lost)
                failed = await services.authority.apply(wanted)
            assert failed.status is OutcomeStatus.UNAVAILABLE
            assert await services.bindings.operation("op-view") is None
            assert await services.statements.all_statements() == before
            assert await _asked(services, "alice") == [Verdict.DENIED, Verdict.DENIED]

            assert (await services.authority.apply(wanted)).status is OutcomeStatus.COMPLETE
            assert await _asked(services, "alice") == [Verdict.DENIED, Verdict.ALLOWED]
            assert [m.scope for m in await services.bindings.memberships_for("alice")] == [
                ROOM_PRIMARY]
    finally:
        await engine.dispose()
