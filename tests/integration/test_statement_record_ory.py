"""Access statements in Postgres, answered from there and published to real Ory Keto.

Covers grant/deny/revoke, multi-source holds and roster departure, space grants
and room aliases, narrowing outages and crashes, removed-room tolerance, and
idempotent reconcile refills after an emptied Keto.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from uuid import uuid4

import aiohttp

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import Action, Effect, Identity, Question, Statement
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
    unavailable,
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
from nora.domain.resource_registry import room_address, unit_address
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_authority import AuthorityService
from nora.people.wire import managed_services
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.managed import FakeIdentityRegistry, FakeLinkRequests
from tests.integration.managed_ory import keto as keto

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
    person_id: str,
    actions: frozenset[Action],
    effect: Effect = Effect.ALLOW,
) -> Operation:
    return Operation(
        operation_id=op_id,
        kind=kind,
        actor=OPERATOR,
        target=Target(TargetKind.SCOPE, scope=scope),
        payload=AccessChange(effect=effect, subject=Identity(person_id), actions=actions),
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


def _services(engine, session, policy, read_url, write_url) -> ManagedServices:
    return managed_services(
        managed=ManagedOryConfig(
            kratos_admin_url="http://127.0.0.1:1",
            keto_read_url=read_url,
            keto_write_url=write_url,
            timeout_seconds=10.0,
        ),
        session=session,
        policy=policy,
        engine=engine,
        credentials={},
    )


async def test_grant_deny_revoke_space_and_room_aliases_against_real_keto(
    clean_pg_url, keto, tmp_path,
):
    read_url, write_url = keto
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy, read_url, write_url)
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


async def test_two_sources_roster_departure_and_membership_alone_against_real_keto(
    clean_pg_url, keto, tmp_path,
):
    read_url, write_url = keto
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy, read_url, write_url)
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


async def test_narrowing_while_keto_down_and_crash_between_record_and_publish(
    clean_pg_url, keto, tmp_path,
):
    read_url, write_url = keto
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = _services(engine, session, policy, read_url, write_url)
            try:
                await _bootstrap_operator(services)
                await _register_person(services.bindings, "alice")
                await _register_person(services.bindings, "bob")
                for person in ("alice", "bob"):
                    assert (await services.authority.apply(_access_op(
                        f"op-grant-{person}", kind="grant_access", scope=UNIT,
                        person_id=person, actions=frozenset({Action.SPEAK, Action.VIEW}),
                    ))).status is OutcomeStatus.COMPLETE
                    assert (await services.authority.check(
                        scope=UNIT, person_id=person, permit=Action.SPEAK)).allowed
                    assert (await services.authority.check(
                        scope=ROOM_PRIMARY, person_id=person, permit=Action.SPEAK)).allowed

                # Case A: narrowing while Keto write is down -> unavailable on unit & rooms.
                broken_grants = KetoGrantStore(KetoClient(
                    session=session, read_url=read_url, write_url="http://127.0.0.1:1",
                    timeout_seconds=2.0,
                ))
                down_authority = AuthorityService(
                    services.bindings, services.statements, broken_grants, services.topology,
                )
                outcome = await down_authority.apply(_access_op(
                    "op-revoke-alice", kind="revoke_access", scope=UNIT,
                    person_id="alice", actions=frozenset({Action.SPEAK, Action.VIEW}),
                ))
                assert outcome.status is OutcomeStatus.INCOMPLETE
                # Live Keto still holds the old grant, yet the persisted block makes
                # alice unavailable on BOTH the unit and its child room (bob unaffected).
                assert (
                    await services.authority.check(
                        scope=UNIT, person_id="alice", permit=Action.SPEAK
                    )
                ).verdict is Verdict.UNAVAILABLE
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK
                )).verdict is Verdict.UNAVAILABLE
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="bob", permit=Action.SPEAK)).allowed

                # Reconcile over live Keto clears the block and denies alice everywhere.
                await services.reconcile()
                assert (await services.authority.check(
                    scope=UNIT, person_id="alice", permit=Action.SPEAK)).verdict is Verdict.DENIED
                assert (await services.authority.check(
                    scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK
                )).verdict is Verdict.DENIED

                # Case B: simulated crash between `record` and `publish`.
                class _CrashBeforePublish(KetoGrantStore):
                    async def rebuild(self, registry, statements):
                        return unavailable("simulated-crash-before-publish")

                crashing = AuthorityService(
                    services.bindings,
                    services.statements,
                    _CrashBeforePublish(KetoClient(
                        session=session, read_url=read_url, write_url=write_url,
                    )),
                    services.topology,
                )
                crashed = await crashing.apply(_access_op(
                    "op-deny-bob", kind="grant_access", scope=UNIT,
                    person_id="bob", actions=frozenset({Action.SPEAK}), effect=Effect.DENY,
                ))
                assert crashed.status is OutcomeStatus.INCOMPLETE
            finally:
                await services.aclose()

        # Fresh engine + fresh process sees the persisted block, then reconciles to DENIED.
        fresh_engine = create_sql_engine(clean_pg_url)
        try:
            async with aiohttp.ClientSession() as session:
                fresh = _services(fresh_engine, session, policy, read_url, write_url)
                try:
                    assert (await fresh.authority.check(
                        scope=UNIT, person_id="bob", permit=Action.SPEAK
                    )).verdict is Verdict.UNAVAILABLE
                    assert (await fresh.authority.check(
                        scope=ROOM_PRIMARY, person_id="bob", permit=Action.SPEAK
                    )).verdict is Verdict.UNAVAILABLE
                    await fresh.reconcile()
                    assert (await fresh.authority.check(
                        scope=UNIT, person_id="bob", permit=Action.SPEAK
                    )).verdict is Verdict.DENIED
                    assert (await fresh.authority.check(
                        scope=ROOM_PRIMARY, person_id="bob", permit=Action.SPEAK
                    )).verdict is Verdict.DENIED
                finally:
                    await fresh.aclose()
        finally:
            await fresh_engine.dispose()
    finally:
        await engine.dispose()


async def test_statement_on_removed_room_does_not_block_other_statements(
    clean_pg_url, keto, tmp_path, caplog,
):
    read_url, write_url = keto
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
            before = _services(engine, session, policy_before, read_url, write_url)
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
            after = _services(engine, session, policy_after, read_url, write_url)
            try:
                # Publishing with the removed room gone skips the stale statement
                # (counted in a log line without naming anyone) and publishes the rest.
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


async def test_while_keto_is_away_everything_is_answered_and_it_is_told_afterwards(
    clean_pg_url, keto, tmp_path,
):
    """Nora asks her own record. Keto is only kept for the release before this one."""
    policy, engine = _load_policy(tmp_path), create_sql_engine(clean_pg_url)
    nowhere = "http://127.0.0.1:1"
    try:
        async with aiohttp.ClientSession() as session:
            away = _services(engine, session, policy, nowhere, nowhere)
            await _register_person(away.bindings, "alice")
            await _register_person(away.bindings, "bob")
            assert (await away.statements.change(add=[
                Statement(Identity("alice"), Action.SPEAK, unit_address("family"), Effect.ALLOW),
                Statement(Identity("bob"), Action.VIEW, unit_address("family"), Effect.ALLOW),
            ], operation_id="op-seed")).status is OutcomeStatus.COMPLETE
            asked = [AccessQuestion(ROOM_PRIMARY, who, action)
                     for who in ("alice", "bob") for action in (Action.SPEAK, Action.VIEW)]
            expected = [Verdict.ALLOWED, Verdict.DENIED, Verdict.DENIED, Verdict.ALLOWED]
            assert [a.verdict for a in await away.authority.check_many(asked)] == expected
            assert (await away.authority.publish()).status is not OutcomeStatus.COMPLETE

            back = _services(engine, session, policy, *keto)
            await back.reconcile()
            told = KetoGrantStore(KetoClient(session=session, read_url=keto[0], write_url=nowhere))
            questions = [Question(Identity(one.person_id), False, one.action,
                                  room_address("signal", "primary-room")) for one in asked]
            assert [a.verdict for a in await told.ask(questions, policy.registry)] == expected
    finally:
        await engine.dispose()


async def test_emptied_keto_refills_on_one_reconcile_and_second_pass_writes_nothing(
    clean_pg_url, keto, tmp_path,
):
    read_url, write_url = keto
    policy = _load_policy(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            @dataclass(frozen=True)
            class _CountingKetoClient(KetoClient):
                patches: list[int] = field(default_factory=list)

                async def patch_tuples(self, *, inserts=(), deletes=()):
                    self.patches.append(1)
                    return await super().patch_tuples(inserts=inserts, deletes=deletes)

            keto_client = _CountingKetoClient(
                session=session, read_url=read_url, write_url=write_url, timeout_seconds=10.0,
            )
            grants = KetoGrantStore(keto_client)
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            topology = FileTopologySource(policy)
            services = ManagedServices(
                bindings, statements, grants, topology,
                FakeIdentityRegistry(), FakeLinkRequests(),
            )
            await _bootstrap_operator(services)
            await _register_person(bindings, "alice")
            assert (await services.authority.apply(_access_op(
                "op-seed", kind="grant_access", scope=ROOM_PRIMARY,
                person_id="alice", actions=frozenset({Action.SPEAK, Action.VIEW}),
            ))).status is OutcomeStatus.COMPLETE
            assert (await services.authority.check(
                scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK)).allowed

            # Empty Keto completely out of band.
            existing = await keto_client.all_tuples()
            assert not isinstance(existing, Exception) and existing
            assert (
                await KetoClient.patch_tuples(keto_client, deletes=existing)
            ).status is OutcomeStatus.COMPLETE
            room_addr = await topology.address_of(ROOM_PRIMARY)
            assert room_addr is not None
            assert (await grants.ask(
                (Question(Identity("alice"), False, Action.SPEAK, room_addr),),
                await topology.registry(),
            ))[0].verdict is Verdict.DENIED

            # One reconcile pass refills Keto; a second pass writes nothing.
            keto_client.patches.clear()
            await services.reconcile()
            assert len(keto_client.patches) >= 1
            assert (await services.authority.check(
                scope=ROOM_PRIMARY, person_id="alice", permit=Action.SPEAK)).allowed

            keto_client.patches.clear()
            await services.reconcile()
            assert len(keto_client.patches) == 0
    finally:
        await engine.dispose()
