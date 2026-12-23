"""The two commands that hand people over and make the first admin, on an installation whose Kratos
and Keto stand behind a gateway that lets in only signed calls. The gateway is a stand-in in front
of the real pinned services; nothing here speaks to AWS."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.config_identity import ManagedOryConfig
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.people import managed_services
from nora.policy import load_policy
from scripts import managed_identity_handoff, managed_operator_bootstrap
from tests.infra.signed_gateway import Call, Gateway
from tests.infra.test_signed_ory_calls import _raw
from tests.integration.public_door_world import ory
from tests.integration.test_managed_admission_ory import FULL_POLICY
from tests.integration.test_signed_gateway_ory import SETTINGS, region_gateway
from tests.unit.s3_wire import REGION, made_up_role
from tests.unit.test_managed_admission import IDENTITY

pytestmark = pytest.mark.integration

__all__ = ["ory", "region_gateway"]

ADMIN, UNIT = "ada", "family"
#: Without a Discord server, whose rooms only a running Nora can list before access is published.
POLICY = FULL_POLICY.replace(
    'platform = "discord"\nguild = "100000000000000901"', 'platform = "signal"\nid = "work-room"')
assert "discord" not in POLICY
MANAGES = ("manage_members", "manage_grants", "delegate")

#: Runs a command with an action, against the addresses of `at`.
Command = Callable[..., Awaitable[int]]


@pytest.fixture
def commands(tmp_path: Path, clean_pg_url: str) -> dict[str, Command]:
    identity, policy = tmp_path / "identity.toml", tmp_path / "policy.toml"
    identity.write_text(IDENTITY)
    policy.write_text(POLICY)

    def _target(at: ManagedOryConfig) -> list[str]:
        return ["--policy", str(policy), "--database-url", clean_pg_url,
                "--kratos-admin-url", at.kratos_admin_url, "--keto-read-url", at.keto_read_url,
                "--keto-write-url", at.keto_write_url,
                *(("--region", at.region) if at.region else ())]

    async def _hand_over(action: str, at: ManagedOryConfig = SETTINGS) -> int:
        return await managed_identity_handoff.run(
            [action, "--identity", str(identity), *_target(at)])

    async def _first_admin(action: str, at: ManagedOryConfig = SETTINGS) -> int:
        return await managed_operator_bootstrap.run(
            [action, "--scope-kind", "unit", "--scope-id", UNIT, "--delegatee", ADMIN,
             *_target(at)])

    return {"hand over": _hand_over, "first admin": _first_admin}


@pytest.fixture
async def store(clean_pg_url: str) -> AsyncIterator[SqlBindingStore]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield SqlBindingStore(engine)
    finally:
        await engine.dispose()


async def _somebody(store: SqlBindingStore) -> None:
    """The person to be made admin, so that nothing but its calls can stop the command."""
    made = await store.register(
        person=ManagedPerson(ADMIN, PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            str(uuid.uuid4()), ADMIN, "signal",
            frozenset({Identifier("signal", "uuid", str(uuid.uuid4()))}), AccountState.BOUND))
    assert made.status.value == "complete"


async def _written(store: SqlBindingStore) -> tuple[Any, Any]:
    async with store._engine.connect() as connection:
        journal = (await connection.execute(sa.select(MANAGED_OPERATION))).all()
    return sorted(person.person_id for person in await store.persons()), journal


async def _manages(ory: Any, store: SqlBindingStore, policy: Path) -> set[bool]:
    """Whether the real Keto, asked past the gateway, lets the person manage the unit."""
    async with aiohttp.ClientSession() as http:
        services = managed_services(
            managed=ManagedOryConfig(kratos_admin_url=ory.kratos_admin,
                                     keto_read_url=ory.keto_read, keto_write_url=ory.keto_write),
            session=http, policy=load_policy(policy), engine=store._engine, credentials={})
        return {(await services.authority.check(
            scope=Scope(ScopeKind.UNIT, UNIT), person_id=ADMIN, permit=permit)).allowed
            for permit in MANAGES}


async def test_people_are_handed_over_and_the_first_admin_made_through_the_gateway(
    commands: dict[str, Command], ory: Any, region_gateway: Gateway, store: SqlBindingStore,
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    doors = {}
    for name, command in commands.items():
        region_gateway.let_in.clear()
        for action in ("plan", "apply"):
            assert await command(action) == 0, (name, action, capsys.readouterr())
            assert region_gateway.refused == [] and region_gateway.let_in, (name, action)
        doors[name] = region_gateway.doors()
        if name == "hand over":
            assert await _manages(ory, store, tmp_path / "policy.toml") == {False}
    assert await _manages(ory, store, tmp_path / "policy.toml") == {True}
    assert doors == {"hand over": {"kratos-admin", "keto-read", "keto-write"},
                     "first admin": {"keto-read", "keto-write"}}
    said = capsys.readouterr().out
    assert "target: fresh\n" in said and said.endswith(
        "plan: delegate-management\ncomplete: complete\n")


@pytest.mark.parametrize("action", ["plan", "apply"])
@pytest.mark.parametrize("name", ["hand over", "first admin"])
async def test_without_a_role_a_command_names_the_setting_and_changes_nothing(
    commands: dict[str, Command], store: SqlBindingStore, monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, action: str,
) -> None:
    made_up_role(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    if name == "first admin":
        await _somebody(store)
    before = await _written(store)
    assert await commands[name](action) == 3
    said = capsys.readouterr()
    assert said.out.splitlines()[-1] == (
        f'unavailable: [identity.managed] region "{REGION}" cannot be used: '
        "AWS has no sign-in for this process: give it a role")
    assert said.err == ""
    assert await _written(store) == before


async def test_a_refusal_of_the_gateway_is_told_as_the_services_not_answering(
    commands: dict[str, Command], region_gateway: Gateway, store: SqlBindingStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def _forbidden(_door: str, _rest: str, _call: Call) -> web.Response:
        return web.json_response({"message": "Forbidden"}, status=403)

    region_gateway.behind = _forbidden
    assert await commands["hand over"]("apply") == 3
    assert capsys.readouterr().out.endswith("\nunavailable: remote-status\n")
    await _somebody(store)
    assert await commands["first admin"]("apply") == 3
    assert capsys.readouterr().out == "incomplete: remote-unavailable\n"


async def test_without_the_setting_each_byte_is_as_it_was(
    commands: dict[str, Command], store: SqlBindingStore,
) -> None:
    seen: list[bytes] = []
    async with await asyncio.start_server(
            lambda r, w: _raw(seen, r, w), "127.0.0.1", 0) as server:
        at = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
        unsigned = ManagedOryConfig(**dict.fromkeys(
            ("kratos_admin_url", "keto_read_url", "keto_write_url"), f"http://{at}"))
        assert await commands["hand over"]("plan", unsigned) == 3
        await _somebody(store)
        assert await commands["first admin"]("plan", unsigned) == 3
    start = f"HTTP/1.1\r\nHost: {at}\r\nAccept: application/json\r\n"
    assert [one.decode() for one in seen] == [
        f"GET /admin/identities/by/external/{ADMIN} {start}\r\n",
        f"POST /relation-tuples/batch/check {start}Content-Type: application/json\r\n"
        'Content-Length: 109\r\n\r\n{"tuples": [{"namespace": "Unit", "object": "family", '
        '"relation": "delegate", "subject_id": "identity:ada"}]}',
    ]
