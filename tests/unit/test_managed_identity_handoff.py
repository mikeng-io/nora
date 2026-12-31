"""The `managed_identity_handoff` command — plan/apply/refusal/exit codes —
through the real `run` entry point over the managed fakes."""

import argparse
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from nora.domain.managed import OperationJournalState, Outcome, unavailable
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.people.adapters.managed_handoff import KratosAdmission, SqlAdmissionProbe
from nora.people.adapters.record_grant_store import RecordGrantStore
from nora.people.app.managed_admission import FileAdmission, prepare
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
)
from nora.testing.statement_record import FakeStatementRecord
from scripts.managed_identity_handoff import (
    COMPLETE,
    REFUSED,
    RETRYABLE,
    _target_services,
    run,
)
from tests.fakes import FakeAdmissionKratos, FakeAdmissionProbe

IDENTITY = """\
[persons.miles]
name = "Miles"

[[persons.miles.signal]]
phone = "+85200000001"
label = "personal"
"""

POLICY = """\
default = "deny"

[[conversations]]
platform = "signal"
id = "generated-room-a"
unit = "family"
label = "Room A"
persons = ["miles"]

[units.family]
"""


@pytest.fixture
def sources(tmp_path):
    identity_path = tmp_path / "identity.toml"
    policy_path = tmp_path / "policy.toml"
    identity_path.write_text(IDENTITY)
    policy_path.write_text(POLICY)
    return identity_path, policy_path


def _services(store=None, statements=None, grants=None, registry=None):
    store = store or FakeBindingStore()
    statements = statements or FakeStatementRecord()
    grants = grants or FakeGrantStore()
    registry = registry or FakeIdentityRegistry()

    @asynccontextmanager
    async def factory():
        yield FileAdmission(
            bindings=store,
            statements=statements,
            grants=grants,
            kratos=FakeAdmissionKratos(registry.identities),
            probe=FakeAdmissionProbe(store, statements),
        )
    return factory, store, grants


async def test_plan_prints_the_import_and_never_touches_a_target(sources):
    identity_path, policy_path = sources
    rc = await run([
        "plan", "--identity", str(identity_path), "--policy", str(policy_path),
    ])
    assert rc == COMPLETE


async def test_plan_refuses_an_invalid_policy(sources, capsys):
    _, policy_path = sources
    policy_path.write_text(POLICY.replace('default = "deny"', 'default = "allow"'))
    rc = await run([
        "plan", "--identity", str(sources[0]), "--policy", str(policy_path),
    ])
    assert rc == REFUSED
    assert "invalid-policy-file" in capsys.readouterr().out


async def test_apply_reports_complete_and_imports(sources):
    factory, store, _ = _services()
    identity_path, policy_path = sources
    rc = await run([
        "apply", "--identity", str(identity_path), "--policy", str(policy_path),
        "--database-url", "generated", "--kratos-admin-url", "generated",
        "--keto-read-url", "generated", "--keto-write-url", "generated",
    ], services=factory)
    assert rc == COMPLETE
    assert "miles" in store.people


async def test_apply_refuses_missing_target_flags(sources):
    identity_path, policy_path = sources
    rc = await run([
        "apply", "--identity", str(identity_path), "--policy", str(policy_path),
        "--database-url", "generated",
    ], services=_services()[0])
    assert rc == REFUSED


@pytest.mark.parametrize(("region", "said"), [
    ("ap-southeast-1", (REFUSED, "refused: invalid-arguments")),
    ("", (RETRYABLE, "unavailable: target-setup")),
])
async def test_a_refused_setting_is_worth_no_retry_beside_a_region_and_reads_as_before_without(
    sources, capsys, region, said,
):
    rc = await run([
        "plan", "--identity", str(sources[0]), "--policy", str(sources[1]),
        "--database-url", "generated", "--kratos-admin-url", "http://127.0.0.1:1",
        "--keto-read-url", "http://127.0.0.1:1", "--keto-write-url", "http://127.0.0.1:1",
        "--region", region, "--timeout-seconds", "0",  # refused with and without a region
    ])
    assert (rc, capsys.readouterr().out.splitlines()[-1]) == said


class _NoWrites(FakeGrantStore):
    def __init__(self) -> None:
        super().__init__()
        self.writes_ok = False

    async def rebuild(self, registry, statements):
        if not self.writes_ok:
            return unavailable("outage")
        return await super().rebuild(registry, statements)


async def test_apply_resume_reports_complete(sources):
    grants = _NoWrites()
    factory, store, _ = _services(grants=grants)
    identity_path, policy_path = sources
    argv = [
        "apply", "--identity", str(identity_path), "--policy", str(policy_path),
        "--database-url", "x", "--kratos-admin-url", "x",
        "--keto-read-url", "x", "--keto-write-url", "x",
    ]
    first = await run(argv, services=factory)
    assert first == RETRYABLE
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.INCOMPLETE
    grants.writes_ok = True
    rc = await run(argv, services=factory)
    assert rc == COMPLETE
    journal = next(iter(store.operations.values()))
    assert journal.state is OperationJournalState.COMPLETE


async def test_apply_binds_the_effect_captured_before_setup(sources, capsys):
    """A source file changed between the plan-time capture and service
    setup cannot swap the effect — the durable archive, digests and
    memberships all describe the FIRST capture, and the next run simply
    names a different import."""
    identity_path, policy_path = sources
    factory, store, _ = _services()
    expected = prepare(identity_path, policy_path)
    assert not isinstance(expected, Outcome)

    @asynccontextmanager
    async def setup_time_change():
        policy_path.write_text(POLICY.replace(
            'persons = ["miles"]', 'persons = ["miles", "ada"]'))
        identity_path.write_text(IDENTITY.replace(
            'name = "Miles"', 'name = "Changed"'))
        async with factory() as admission:
            yield admission

    argv = [
        "apply", "--identity", str(identity_path), "--policy", str(policy_path),
        "--database-url", "generated", "--kratos-admin-url", "generated",
        "--keto-read-url", "generated", "--keto-write-url", "generated",
    ]
    assert await run(argv, services=setup_time_change) == COMPLETE
    journal = next(iter(store.operations.values()))
    assert journal.operation_id == expected.import_id
    assert dict(journal.snapshot) == dict(expected.snapshot)
    assert journal.snapshot["sources"] == {
        "identity_toml": IDENTITY, "policy_toml": POLICY}
    assert f"plan {journal.operation_id}" in capsys.readouterr().out
    # The changed files now name a DIFFERENT import — refused, not applied over.
    assert await run(argv, services=factory) == REFUSED
    assert len(store.operations) == 1


async def test_default_composition_never_reopens_the_source_paths(sources):
    """The real `_target_services` factory wires entirely from the captured
    effect — files destroyed after prepare cannot break or re-plan setup."""
    identity_path, policy_path = sources
    prepared = prepare(identity_path, policy_path)
    assert not isinstance(prepared, Outcome)
    identity_path.write_text("[[[ unparseable")
    policy_path.write_text("[[[ unparseable")
    args = argparse.Namespace(
        database_url="postgresql+asyncpg://generated.invalid/generated",
        kratos_admin_url="http://generated.invalid",
        keto_read_url="http://generated.invalid",
        keto_write_url="http://generated.invalid",
        kratos_admin_key_env="", keto_key_env="", region="", timeout_seconds=5.0)
    async with _target_services(args, prepared) as admission:
        assert isinstance(admission.bindings, SqlBindingStore)
        assert isinstance(admission.statements, SqlStatementRecord)
        assert isinstance(admission.grants, RecordGrantStore)
        assert isinstance(admission.grants._published, KetoGrantStore)
        assert isinstance(admission.kratos, KratosAdmission)
        assert isinstance(admission.probe, SqlAdmissionProbe)


def test_plan_subprocess_uses_the_real_loaders(tmp_path):
    identity_path = tmp_path / "identity.toml"
    policy_path = tmp_path / "policy.toml"
    identity_path.write_text(IDENTITY)
    policy_path.write_text(POLICY.replace('default = "deny"', 'default = "allow"'))
    root = Path(__file__).parents[2]
    result = subprocess.run(  # noqa: S603 - this interpreter, this repo's script
        [sys.executable, "scripts/managed_identity_handoff.py",
         "plan", "--identity", str(identity_path),
         "--policy", str(policy_path)],
        capture_output=True, text=True, cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)},
    )
    assert result.returncode == REFUSED
    assert "invalid-policy-file" in result.stdout
