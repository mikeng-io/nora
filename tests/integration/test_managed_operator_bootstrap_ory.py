"""Run the local bootstrap entry point against disposable PostgreSQL and Keto."""

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.config_identity import ManagedOryConfig
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    CheckResult,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    room_scope_id,
    unavailable,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.people.adapters.keto_authority import KetoAuthorityBackend
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_ops import _op_snapshot
from nora.people.wire import managed_services
from nora.policy import load_policy
from scripts.managed_operator_bootstrap import _delegation, main
from tests.integration.managed_ory import keto as keto

UNIT = Scope(ScopeKind.UNIT, "generated-unit")
SIBLING = Scope(ScopeKind.UNIT, "generated-sibling")
ROOM = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room"))
WORKSPACE = Scope(ScopeKind.WORKSPACE, "default")
PERMITS = {"manage_members", "manage_grants", "delegate"}
COMMAND = "scripts.managed_operator_bootstrap"
DRIVER = "tests.integration.test_managed_operator_bootstrap_ory"


@dataclass
class BootstrapTarget:
    person: str
    policy: Path
    database: str
    ory: ManagedOryConfig
    services: ManagedServices
    engine: AsyncEngine

    async def cli(
        self, action, *, delegatee=None, write_url=None, driver=None, env=None,
    ):
        entry = ["-m", COMMAND] if driver is None else [
            "-c", f"from {DRIVER} import {driver}; {driver}()",
        ]
        process = await asyncio.create_subprocess_exec(
            sys.executable, *entry, action, "--policy", str(self.policy),
            "--scope-kind", UNIT.kind.value, "--scope-id", UNIT.id,
            "--delegatee", delegatee or self.person, "--database-url", self.database,
            "--kratos-admin-url", self.ory.kratos_admin_url,
            "--keto-read-url", self.ory.keto_read_url,
            "--keto-write-url", write_url or self.ory.keto_write_url,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        return process.returncode, stdout.decode(), stderr.decode()

    async def journal(self):
        async with self.engine.connect() as connection:
            return (await connection.execute(
                sa.select(MANAGED_OPERATION).order_by(MANAGED_OPERATION.c.operation_id),
            )).mappings().all()

    async def relations(self):
        rows = {}
        for scope in (UNIT, ROOM, SIBLING, WORKSPACE):
            result = await self.services.backend.scope_relations_on(scope=scope)
            assert not isinstance(result, CheckResult)
            rows[scope] = result
        return rows


@pytest.fixture
async def target(clean_pg_url, keto, tmp_path):
    read_url, write_url = keto
    ory = ManagedOryConfig(
        keto_read_url=read_url, keto_write_url=write_url,
        kratos_admin_url="http://127.0.0.1:1",
    )
    person_id = f"generated-person-{uuid4()}"
    policy = tmp_path / "policy.toml"
    policy.write_text(f"""\
[[conversations]]
platform = "signal"
id = "generated-room"
label = "Generated room"
unit = "{UNIT.id}"
persons = ["{person_id}"]

[[conversations]]
platform = "signal"
id = "generated-sibling-room"
label = "Generated sibling room"
unit = "{SIBLING.id}"
persons = ["{person_id}"]
""")
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = managed_services(
                managed=ory, session=session, engine=engine, policy=load_policy(policy),
                credentials={},
            )
            try:
                # The handoff supplies the existing person and room containment.
                account = ManagedAccount(
                    str(uuid4()), person_id, "signal",
                    frozenset({Identifier("signal", "uuid", str(uuid4()))}),
                    AccountState.BOUND,
                )
                registered = await services.bindings.register(
                    person=ManagedPerson(person_id, PersonLifecycle.ACTIVE),
                    account=account, membership=None,
                )
                assert registered.status is OutcomeStatus.COMPLETE
                for scope, parent in ((ROOM, UNIT), (SIBLING, WORKSPACE)):
                    seeded = await services.backend.publish_containment(scope=scope, parent=parent)
                    assert seeded.status is OutcomeStatus.COMPLETE
                yield BootstrapTarget(person_id, policy, clean_pg_url, ory, services, engine)
            finally:
                await services.aclose()
    finally:
        await engine.dispose()


async def _assert_admin_scope(target, *, expected=Verdict.ALLOWED):
    for scope, verdict in ((UNIT, expected), (ROOM, expected), (SIBLING, Verdict.DENIED)):
        for permit in sorted(PERMITS):
            result = await target.services.authority.check(
                scope=scope, person_id=target.person, permit=permit,
            )
            assert result.verdict is verdict, (scope, permit, result)


async def test_plan_leaves_journal_and_relations_unchanged(target):
    before = await target.relations()
    assert before[ROOM]  # Read the seeded containment from Keto.
    assert await target.journal() == []
    assert await target.cli("plan") == (0, "plan: delegate-management\n", "")
    assert await target.journal() == []
    assert await target.relations() == before


async def test_apply_grants_admin_on_the_unit_and_its_rooms_and_not_a_sibling(target):
    await _assert_admin_scope(target, expected=Verdict.DENIED)
    assert await target.cli("apply") == (0, "complete: complete\n", "")
    await _assert_admin_scope(target)
    journal, = await target.journal()
    assert journal["state"] == OperationJournalState.COMPLETE.value
    assert journal["steps"]["readback"] == "done"


async def test_unknown_delegatee_is_refused_and_writes_nothing(target):
    before = await target.relations()
    assert await target.services.bindings.person(target.person) is not None
    assert await target.cli("apply", delegatee=f"unknown-{uuid4()}") == (
        2, "refused: unknown-person\n", "",
    )
    assert await target.journal() == []
    assert await target.relations() == before


async def test_completed_apply_rerun_has_no_second_effect(target):
    assert await target.cli("apply") == (0, "complete: complete\n", "")
    before = await target.relations()
    journal, = await target.journal()
    assert journal["steps"]["readback"] == "done"
    # Only the recorded receipt can succeed when no Keto write listener is available.
    assert await target.cli("apply", write_url="http://127.0.0.1:1") == (
        0, "complete: replayed\n", "",
    )
    assert await target.journal() == [journal]
    assert await target.relations() == before


def _interrupt_main():
    async def unavailable_grant(self, **kwargs):
        return unavailable("transport: injected interruption")

    # Containment completes against Keto before the first grant is interrupted.
    with patch.object(KetoAuthorityBackend, "put_relation", unavailable_grant):
        main()


async def _interrupt(target):
    assert await target.cli("apply", driver="_interrupt_main") == (
        3, "unavailable: remote-unavailable\n", "",
    )
    journal, = await target.journal()
    assert journal["state"] == OperationJournalState.INCOMPLETE.value
    assert journal["steps"] == {
        "containment": "done", "authority": "pending", "readback": "pending",
    }
    await _assert_admin_scope(target, expected=Verdict.DENIED)
    return journal["operation_id"]


async def test_interrupted_apply_resumes_on_rerun(target):
    operation_id = await _interrupt(target)
    assert await target.cli("apply") == (0, "complete: complete\n", "")
    journal, = await target.journal()
    assert journal["operation_id"] == operation_id
    assert journal["state"] == OperationJournalState.COMPLETE.value
    assert journal["steps"]["readback"] == "done"
    await _assert_admin_scope(target)


async def test_rerun_refuses_a_recorded_operation_with_a_different_effect(target):
    wanted = _delegation(UNIT, target.person)
    other = _delegation(SIBLING, target.person)
    foreign = OperationRecord(
        wanted.operation_id, other.kind, OperationJournalState.INCOMPLETE,
        MappingProxyType({"containment": "done", "authority": "pending", "readback": "pending"}),
        snapshot=_op_snapshot(other),
    )
    recorded = await target.services.bindings.record_operation(foreign)
    assert recorded.status is OutcomeStatus.COMPLETE
    before = await target.relations()
    journal, = await target.journal()
    assert await target.cli("apply") == (2, "refused: operation-conflict\n", "")
    assert await target.journal() == [journal]
    assert await target.relations() == before


def _store_failure_main():
    from nora.infra.sql import managed_identity

    names = ("BOOTSTRAP_TEST_PERSON", "BOOTSTRAP_TEST_ENDPOINT", "BOOTSTRAP_TEST_TOKEN")
    private_values = tuple(os.environ[name] for name in names)
    events = Path(os.environ["BOOTSTRAP_TEST_EVENTS"])

    def record_event(*event):
        with events.open("a") as output:
            print(json.dumps(event), file=output)

    class MutationFailure:
        def __init__(self, caller):
            self.caller = caller

        async def __aenter__(self):
            record_event("mutation", self.caller)
            person, endpoint, token = private_values
            raise RuntimeError(f"{person} {endpoint} {token}")

        async def __aexit__(self, *_):
            return False

    class FailingMutationStore:
        def __init__(self, *, engine):
            self.store = SqlBindingStore(engine)

        def __getattr__(self, name):
            return getattr(self.store, name)

        async def operation(self, operation_id):
            caller = sys._getframe(1).f_code.co_qualname
            record_event("operation", caller, operation_id)
            return await self.store.operation(operation_id)

        def mutation(self):
            return MutationFailure(sys._getframe(1).f_code.co_qualname)

    # managed_services imports this constructor before creating AuthorityService.
    with patch.object(managed_identity, "SqlBindingStore", FailingMutationStore):
        main()


async def _store_failure(target, tmp_path):
    events = tmp_path / "bootstrap-events.jsonl"
    private = {
        "BOOTSTRAP_TEST_PERSON": target.person,
        "BOOTSTRAP_TEST_ENDPOINT": f"https://{uuid4()}.invalid/private",
        "BOOTSTRAP_TEST_TOKEN": f"test_bearer_{uuid4().hex}",
    }
    result = await target.cli("apply", driver="_store_failure_main", env={
        **os.environ, **private, "BOOTSTRAP_TEST_EVENTS": str(events),
    })
    return [json.loads(line) for line in events.read_text().splitlines()], result, private.values()


def _assert_bounded_store_failure(result, private_values):
    rc, stdout, stderr = result
    assert rc == 3
    assert stdout == "unavailable: store-failure\n"
    assert stderr == ""
    for private in (*private_values, "Traceback"):
        assert private not in stdout
        assert private not in stderr


async def test_store_failure_in_apply_prints_only_fixed_codes(target, tmp_path):
    events, result, private = await _store_failure(target, tmp_path)
    first_mutation = next(event for event in events if event[0] == "mutation")
    assert first_mutation == ["mutation", "AuthorityService.apply"]
    _assert_bounded_store_failure(result, private)


async def test_store_failure_in_replay_prints_only_fixed_codes(target, tmp_path):
    operation_id = await _interrupt(target)
    events, result, private = await _store_failure(target, tmp_path)
    assert events[0] == ["operation", "_delegate", operation_id]
    first_mutation = next(event for event in events if event[0] == "mutation")
    assert first_mutation == ["mutation", "AuthorityService.apply_replay"]
    _assert_bounded_store_failure(result, private)
