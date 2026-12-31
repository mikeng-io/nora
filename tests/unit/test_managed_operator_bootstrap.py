"""Acceptance of the installation command's private operation boundary."""

import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from nora.domain.access_contract import INSTANCE_ACTIONS, MANAGEMENT_ACTIONS, Action, Identity
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.domain.management import ActorKind, Delegation, Scope, ScopeKind, TargetKind
from nora.domain.resource_registry import INSTANCE
from nora.people import wire
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.statement_record import FakeStatementRecord
from scripts.managed_operator_bootstrap import run

PERSON = "generated-bootstrap-person"
UNIT = "generated-bootstrap-unit"


@pytest.fixture
def command(tmp_path, monkeypatch):
    policy = tmp_path / "policy.toml"
    policy.write_text(f"""\
[[conversations]]
platform = "signal"
id = "generated-room"
label = "Generated room"
unit = "{UNIT}"
persons = ["{PERSON}"]
""")
    bindings = FakeBindingStore()
    bindings.people[PERSON] = ManagedPerson(PERSON, PersonLifecycle.ACTIVE)
    statements = FakeStatementRecord()
    grants = FakeGrantStore(statements)
    services = ManagedServices(
        bindings, statements, grants,
        FakeTopologySource(units={UNIT}),
        FakeIdentityRegistry(), FakeLinkRequests(),
    )
    submit = AsyncMock(wraps=services.authority.apply)
    services.authority.apply = submit
    monkeypatch.setattr(wire, "managed_services", lambda **_: services)

    def arguments(action, *, kind="unit", scope_id=UNIT):
        return [
            action, "--scope-kind", kind, "--scope-id", scope_id, "--delegatee", PERSON,
            "--policy", str(policy), "--database-url", "postgresql+asyncpg://localhost/generated",
            "--kratos-admin-url", "http://127.0.0.1:1",
            "--keto-read-url", "http://127.0.0.1:2", "--keto-write-url", "http://127.0.0.1:3",
        ]

    return arguments, submit, grants


@pytest.mark.parametrize(("kind", "scope_id"), [("unit", UNIT), ("instance", INSTANCE.key)])
async def test_apply_submits_one_installation_delegate(command, capsys, kind, scope_id):
    arguments, submit, _ = command
    assert await run(arguments("apply", kind=kind, scope_id=scope_id)) == 0
    submit.assert_awaited_once()
    op, = submit.await_args.args
    assert op.kind == "delegate"
    assert op.actor.kind is ActorKind.INSTALLATION
    assert op.target.kind is TargetKind.SCOPE
    assert op.target.scope == Scope(ScopeKind(kind), scope_id)
    # Never the rooms, which its file holds, and on a unit not the two of the instance alone.
    given = MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS}
    assert op.payload == Delegation(subject=Identity(PERSON), actions=(
        given if kind == "instance" else given - INSTANCE_ACTIONS))
    assert capsys.readouterr().out == "complete: complete\n"


@pytest.mark.parametrize(("kind", "code"), [("instance", 0), ("unit", 2)])
async def test_only_the_instance_needs_no_id(command, capsys, kind, code):
    arguments, submit, _ = command
    asked = arguments("apply", kind=kind)
    del asked[asked.index("--scope-id"):asked.index("--scope-id") + 2]
    assert await run(asked) == code
    if code:
        assert capsys.readouterr().out == "refused: invalid-arguments\n"
        submit.assert_not_awaited()
    else:
        assert submit.await_args.args[0].target.scope == Scope(ScopeKind.INSTANCE, INSTANCE.key)


async def test_room_scope_is_refused_before_submission(command, capsys):
    arguments, submit, _ = command
    assert await run(arguments("apply", kind="room")) == 2
    assert capsys.readouterr().err == "refused: invalid-arguments\n"
    submit.assert_not_awaited()


async def test_plan_submits_nothing(command, capsys):
    arguments, submit, _ = command
    assert await run(arguments("plan")) == 0
    assert capsys.readouterr().out == "plan: delegate-management\n"
    submit.assert_not_awaited()


async def test_statements_that_cannot_be_written_exit_3_and_report_nothing_complete(
    command, capsys, monkeypatch,
):
    arguments, submit, grants = command
    monkeypatch.setattr(grants.statements, "change", AsyncMock(side_effect=ConnectionError))
    assert await run(arguments("apply")) == 3
    submit.assert_awaited_once()
    captured = capsys.readouterr()
    assert captured.out.startswith("unavailable: ")
    assert captured.err == ""


def test_no_nora_module_imports_the_bootstrap():
    runtime = Path(__file__).resolve().parents[2] / "nora"
    for source in runtime.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_bytes(), filename=str(source))):
            if isinstance(node, ast.ImportFrom):
                assert "managed_operator_bootstrap" not in (node.module or "").split("."), source
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert all(
                    "managed_operator_bootstrap" not in name.name.split(".") for name in node.names
                ), source
