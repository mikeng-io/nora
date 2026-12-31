"""The installation-only admission command against real PostgreSQL, Kratos and Keto."""

import aiohttp

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import Action, Identity, Question, evaluate
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import (
    OutcomeStatus,
    Verdict,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import INSTANCE_SCOPE
from nora.infra.ory.kratos import KratosClient
from nora.infra.sql import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people.app.managed_admission import plan
from nora.people.app.portal_access import ViewerScopes, viewer_scopes
from nora.people.wire import managed_services
from nora.persons import load_persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from scripts.managed_identity_handoff import COMPLETE, REFUSED, run
from tests.integration.managed_ory import ory as ory
from tests.unit.test_managed_admission import IDENTITY, ONLY_PRIVATE, POLICY

EXPLICIT_POLICY = POLICY.replace('persons = "*"', 'persons = ["miles", "ada", "listed_only"]')

FULL_POLICY = """\
default = "deny"

[units.family]
primary = true

[units.work]

[dm]
persons = ["ada"]

[admin]
persons = ["miles"]

[[conversations]]
platform = "signal"
id = "generated-room-a"
also_ids = ["generated-room-a-old"]
unit = "family"
label = "Room A"
persons = ["miles"]

[[conversations]]
platform = "signal"
id = "generated-room-open"
unit = "family"
label = "Open Room"
persons = "*"

[[conversations]]
platform = "discord"
guild = "100000000000000901"
unit = "work"
label = "Work Server"
persons = ["ada"]
"""


def _arguments(command, identity, policy, database, endpoints):
    return [
        command, "--identity", str(identity), "--policy", str(policy),
        "--database-url", database, "--kratos-admin-url", endpoints.kratos_admin,
        "--keto-read-url", endpoints.keto_read, "--keto-write-url", endpoints.keto_write,
    ]


async def _assert_imported_mapping(services, persons):
    for person_id in persons.by_person:
        assert await services.bindings.person(person_id) is not None
        state = await services.registry.identity_state(external_id=person_id)
        assert state.verdict is Verdict.ALLOWED
        for account in persons.accounts_for(person_id):
            observed_ids = set()
            for identifier in account.identifiers:
                observed = await services.bindings.record_for(account=identifier)
                assert observed is not None and observed.person_id == person_id
                assert observed.identifiers == account.identifiers
                assert observed.label == account.label
                observed_ids.add(observed.account_id)
            assert len(observed_ids) == 1
    assert len(await services.bindings.accounts_for("miles")) == 3
    assert await services.bindings.canonical_person("miles_old") == "miles"
    outcome, traits = await services.registry.identity_traits(external_id="miles")
    assert outcome.status is OutcomeStatus.COMPLETE
    assert traits is not None and traits["social"] is False
    for platform, room, person, expected in (
        ("signal", "generated-room-a", "miles", Verdict.ALLOWED),
        ("signal", "generated-room-a", "ada", Verdict.DENIED),
        ("signal", "generated-room-b", "miles", Verdict.ALLOWED),
        ("discord", "generated-g1/c1", "miles", Verdict.DENIED),
        ("discord", "generated-g1/c1", "ada", Verdict.ALLOWED),
    ):
        scope = Scope(ScopeKind.ROOM, room_scope_id(platform, room))
        assert (await services.authority.check(
            scope=scope, person_id=person, permit="view")).verdict is expected


async def test_initial_admission_uses_real_ory_and_retains_the_exact_source(
    clean_pg_url, tmp_path, ory, capsys,
):
    identity = tmp_path / "identity.toml"
    policy = tmp_path / "policy.toml"
    identity.write_text(IDENTITY)
    policy.write_text(EXPLICIT_POLICY)
    persons = load_persons(identity)
    engine = create_sql_engine(clean_pg_url)
    store = SqlBindingStore(engine)
    def arguments(command):
        return _arguments(command, identity, policy, clean_pg_url, ory)
    try:
        assert await run(arguments("plan")) == COMPLETE
        assert not await store.persons()
        assert await run(arguments("apply")) == COMPLETE
        async with aiohttp.ClientSession() as session:
            services = managed_services(
                managed=ManagedOryConfig(
                    kratos_admin_url=ory.kratos_admin, keto_read_url=ory.keto_read,
                    keto_write_url=ory.keto_write,
                ),
                session=session, policy=load_policy(policy), engine=engine, credentials={},
            )
            try:
                await _assert_imported_mapping(services, persons)
            finally:
                await services.aclose()
        before = tuple(await store.accounts_for("miles"))
        assert await run(arguments("apply")) == COMPLETE
        assert tuple(await store.accounts_for("miles")) == before
        identity.write_text(IDENTITY + "\n# changed source\n")
        assert await run(arguments("apply")) == REFUSED
        assert tuple(await store.accounts_for("miles")) == before
        identity.write_text(IDENTITY)
        journal = await store.operation(plan(identity, policy).import_id)
        assert journal is not None and "sources" in journal.snapshot
        assert journal.snapshot["sources"] == {
            "identity_toml": IDENTITY, "policy_toml": EXPLICIT_POLICY,
        }
        assert not await store.identity_held("miles")
        output = capsys.readouterr().out
        assert "target: fresh" in output and "refused: different-import" in output
        assert "+852" not in output and "generated-room-a" not in output
    finally:
        await engine.dispose()


async def test_a_target_connected_plan_refuses_the_held_external_id_real_kratos_shows(
    clean_pg_url, tmp_path, ory, capsys,
):
    """The SAME preflight read apply runs, against the real admin API: an
    identity already holding an imported person's `external_id` refuses the
    fresh claim before a single write — through the command, for plan and
    apply alike."""
    identity = tmp_path / "identity.toml"
    policy = tmp_path / "policy.toml"
    identity.write_text(IDENTITY)
    policy.write_text(EXPLICIT_POLICY)
    engine = create_sql_engine(clean_pg_url)
    store = SqlBindingStore(engine)
    try:
        async with aiohttp.ClientSession() as session:
            outcome, foreign = await KratosClient(
                session=session, admin_url=ory.kratos_admin,
            ).create_identity(
                external_id="miles", traits={"display_name": "generated-foreign"},
            )
            assert outcome.status is OutcomeStatus.COMPLETE and foreign is not None
        assert await run(_arguments(
            "plan", identity, policy, clean_pg_url, ory)) == REFUSED
        assert await run(_arguments(
            "apply", identity, policy, clean_pg_url, ory)) == REFUSED
        assert not await store.persons()
        output = capsys.readouterr().out
        assert "refused: kratos-correlation-present" in output
        assert "miles" not in output and "generated-foreign" not in output
    finally:
        await engine.dispose()


async def test_admission_of_server_open_room_dm_and_admin_matches_file_answers(
    clean_pg_url, tmp_path, ory,
):
    """Importing a policy with a server, open room, `[dm]` and `[admin]` answers
    identically before and after across every registered resource, action and subject."""
    identity = tmp_path / "identity.toml"
    policy_path = tmp_path / "policy.toml"
    identity.write_text(IDENTITY)
    policy_path.write_text(FULL_POLICY)
    assert await run(_arguments("apply", identity, policy_path, clean_pg_url, ory)) == COMPLETE
    channels = StaticChannelDirectory({"100000000000000901": {"chan-1": "General"}}, threads={})
    loaded = load_policy(policy_path, channels=channels)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = managed_services(
                managed=ManagedOryConfig(
                    kratos_admin_url=ory.kratos_admin,
                    keto_read_url=ory.keto_read,
                    keto_write_url=ory.keto_write,
                ),
                session=session,
                policy=loaded,
                engine=engine,
                credentials={},
            )
            try:
                # Publish once more with the discovered Discord channel present so
                # the space grant reaches the discovered room in Keto too.
                assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE
                registry = await services.topology.registry()
                questions = []
                expected = []
                for held in registry.registered():
                    if held.retired:
                        continue
                    for action in Action:
                        for sender in (
                            Identity("miles"),
                            Identity("ada"),
                            Identity("unknown-person"),
                            None,
                        ):
                            q = Question(sender, False, action, held.address)
                            questions.append(q)
                            expected.append(evaluate(q, loaded.statements, registry))
                actual = await services.grants.ask(questions, registry)
                for q, exp, got in zip(questions, expected, actual, strict=True):
                    assert (got.verdict is Verdict.ALLOWED) is (exp is ContractVerdict.ALLOWED), (
                        q, exp, got
                    )
                # Retired id resolves to survivor and keeps identical answers;
                # primary unit direct and discovered room via space both allow.
                assert (await services.authority.check(
                    scope=Scope(ScopeKind.UNIT, "family"), person_id="ada", permit=Action.DIRECT,
                )).allowed
                assert (await services.authority.check(
                    scope=Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-open")),
                    person_id=None, permit=Action.SPEAK,
                )).allowed
                assert (await services.authority.check(
                    scope=Scope(
                        ScopeKind.ROOM,
                        room_scope_id("discord", "100000000000000901/chan-1"),
                    ),
                    person_id="ada", permit=Action.SPEAK,
                )).allowed
                assert (await services.authority.check(
                    scope=Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room-a-old")),
                    person_id="miles_old", permit=Action.SPEAK,
                )).allowed
                assert (await services.authority.check(
                    scope=INSTANCE_SCOPE,
                    person_id="miles", permit=Action.DELEGATE,
                )).allowed
            finally:
                await services.aclose()
    finally:
        await engine.dispose()


async def test_a_policy_with_only_private_chats_is_imported_and_shows_each_their_own_unit(
    clean_pg_url, tmp_path, ory,
):
    identity, policy = tmp_path / "identity.toml", tmp_path / "policy.toml"
    identity.write_text(IDENTITY)
    policy.write_text(ONLY_PRIVATE)
    assert await run(_arguments("apply", identity, policy, clean_pg_url, ory)) == COMPLETE
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = managed_services(
                managed=ManagedOryConfig(
                    kratos_admin_url=ory.kratos_admin, keto_read_url=ory.keto_read,
                    keto_write_url=ory.keto_write,
                ),
                session=session, policy=load_policy(policy), engine=engine, credentials={},
            )
            try:
                async def seen(viewer):
                    return await viewer_scopes(
                        viewer, topology=services.topology, authority=services.authority)

                alone = frozenset({"alone"})
                assert await seen("ada") == ViewerScopes(
                    units=alone, rooms=frozenset(), direct_units=alone)
                assert await seen("miles") == ViewerScopes(units=frozenset(), rooms=frozenset())
            finally:
                await services.aclose()
    finally:
        await engine.dispose()
