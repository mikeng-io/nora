"""`nora access compare` as the host runs it, on real Postgres and real Keto: an installation of
twelve people and sixty rooms that agrees, and one difference of each kind that it finds."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa

from nora.app import cli
from nora.config.identity import IdentityBackendConfig, ManagedOryConfig
from nora.domain.access_contract import (
    ANYONE,
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    Statement,
    derived_from,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.resource_registry import INSTANCE, DiscoveredRooms, room_address, unit_address
from nora.infra.ory.keto import KetoClient, RelationTuple
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.resource_registry import SqlResourceRegistryStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import AuthorityService, KetoGrantStore
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from tests.builders import override_config
from tests.integration.managed_ory import keto as keto

pytestmark = pytest.mark.integration

GUILD = "100000000000000777"
CHANNELS = {f"10000000000000{n:04d}": f"channel-{n}" for n in range(40)}
PEOPLE = [f"made-up-person-{n:02d}" for n in range(12)]
UNIT = unit_address("family")
ROOMS = [f"made-up-room-{n:02d}" for n in range(20)]
POLICY = f"""\
default = "deny"

[units.family]
primary = true

[[conversations]]
platform = "discord"
guild = "{GUILD}"
unit = "family"
label = "Family Server"
persons = []
""" + "".join(f"""
[[conversations]]
platform = "signal"
id = "{room}"
unit = "family"
label = "{room}"
persons = []
""" for room in ROOMS)


def _statements() -> set[Statement]:
    allow, held = Effect.ALLOW, set()
    for number, person in enumerate(map(Identity, PEOPLE)):
        held.add(Statement(person, Action.DIRECT, UNIT, allow))
        for room in ROOMS[number % 5::5]:
            for action in (Action.SPEAK, Action.VIEW):
                held.add(Statement(person, action, room_address("signal", room), allow,
                                   derived_from("roster:made-up")))
        for channel in sorted(CHANNELS)[number::7]:
            held.add(Statement(person, Action.VIEW, room_address("discord", f"{GUILD}/{channel}"),
                               allow))
    held |= {Statement(Identity(PEOPLE[0]), action, INSTANCE, allow)
             for action in MANAGEMENT_ACTIONS}
    held |= {Statement(ANYONE, action, room_address("signal", ROOMS[0]), allow)
             for action in (Action.SPEAK, Action.VIEW)}
    held.add(Statement(Identity(PEOPLE[3]), Action.SPEAK, room_address("signal", ROOMS[0]),
                       Effect.DENY))
    return held


@dataclass
class _Installation:
    engine: Any
    cfg: Any
    keto: KetoClient
    capsys: pytest.CaptureFixture[str]

    async def compare(self) -> tuple[int, str]:
        parser = argparse.ArgumentParser()
        cli.add_subcommands(parser.add_subparsers(), argparse.ArgumentParser(add_help=False))
        args = parser.parse_args(["access", "compare"])
        code = await args.func(args)
        told = self.capsys.readouterr()
        for secret in (*PEOPLE, *ROOMS, *CHANNELS, *CHANNELS.values(), GUILD, "family", "Family"):
            assert secret not in told.out + told.err
        return code, told.out

    async def all_that_stands(self) -> tuple[Any, ...]:
        return (await SqlStatementRecord(self.engine).all_statements(),
                await self.keto.all_tuples())


@pytest.fixture
async def installed(
    clean_pg_url: str, keto: tuple[str, str], tmp_path: Path, example_config: Any,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> AsyncIterator[_Installation]:
    path = tmp_path / "policy.toml"
    path.write_text(POLICY, encoding="utf-8")
    cfg = override_config(example_config, {
        "policy_file": path,
        "identity": IdentityBackendConfig(backend="managed", managed=ManagedOryConfig(
            kratos_admin_url="http://127.0.0.1:1", kratos_public_url="http://127.0.0.1:1",
            keto_read_url=keto[0], keto_write_url=keto[1]))})
    monkeypatch.setattr(cli, "_config", lambda _: cfg)
    monkeypatch.setattr(cli, "_database_url", lambda _: clean_pg_url)
    monkeypatch.setattr("nora.people.app.access_comparison._PAUSE_SECONDS", 0)
    engine = create_sql_engine(clean_pg_url)
    try:
        rooms = DiscoveredRooms()
        policy = load_policy(path, channels=StaticChannelDirectory({GUILD: CHANNELS}, threads={}),
                             discovery=rooms)
        policy.registry.refresh()
        await SqlResourceRegistryStore(engine, rooms).flush()
        bindings, record = SqlBindingStore(engine), SqlStatementRecord(engine)
        for number, person in enumerate(PEOPLE):
            assert (await bindings.register(
                person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
                account=ManagedAccount(str(uuid4()), person, "signal", frozenset({
                    Identifier("signal", "uuid", f"made-up-line-{number}")}), AccountState.BOUND),
                membership=None)).status is OutcomeStatus.COMPLETE
        assert (await record.change(add=_statements(), operation_id="made-up")
                ).status is OutcomeStatus.COMPLETE
        async with aiohttp.ClientSession() as http:
            client = KetoClient(http, *keto)
            published = await AuthorityService(
                bindings, record, KetoGrantStore(client), FileTopologySource(policy)).publish()
            assert published.status is OutcomeStatus.COMPLETE
            yield _Installation(engine, cfg, client, capsys)
    finally:
        await engine.dispose()


async def test_an_installation_that_agrees_and_each_planted_difference(
    installed: _Installation,
) -> None:
    before = await installed.all_that_stands()
    code, told = await installed.compare()
    assert code == 0, told
    assert "12 people, nobody and somebody unknown; " in told and "\nno difference\n" in told
    # The instance, the unit, the server, sixty rooms, and one of their own for each somebody.
    assert " 76 resources; " in told
    assert float(told.split(" resources; ")[1].split(" s\n")[0]) < 60
    assert await installed.all_that_stands() == before  # it changed nothing

    # Somebody suspended by the record alone: nothing is published of it, and nothing differs.
    async with installed.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE managed_person SET lifecycle = 'suspended' WHERE person_id = :id"),
            {"id": PEOPLE[1]})
    assert (await installed.compare())[0] == 0

    # What Keto alone holds: a tuple nobody recorded.
    stray = RelationTuple("Room", room_address("signal", ROOMS[7]).key, "grant_view",
                          subject_id=f"identity:{PEOPLE[5]}")
    assert (await installed.keto.patch_tuples(inserts=[stray])).status is OutcomeStatus.COMPLETE
    code, told = await installed.compare()
    assert code == 1 and "\n1 differences\n" in told
    assert _row(told, "view", "group_room")[-3:] == ["0", "1", "0"]
    assert (await installed.keto.patch_tuples(deletes=[stray])).status is OutcomeStatus.COMPLETE

    # What the record alone holds: a deny that was never published.
    unpublished = Statement(Identity(PEOPLE[0]), Action.DELEGATE, INSTANCE, Effect.DENY)
    assert (await SqlStatementRecord(installed.engine).change(
        add=[unpublished], narrow=[Identity(PEOPLE[0])], operation_id="made-up-2",
    )).status is OutcomeStatus.COMPLETE
    code, told = await installed.compare()
    assert code == 1 and "1 people whose access was narrowed and is not published yet" in told
    assert _row(told, "delegate", "group_room")[-3:] == ["0", "60", "0"]


async def test_what_could_not_be_asked_is_never_called_alike(
    installed: _Installation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with installed.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE resource_channel_listing SET listed_at = now() - interval '1 hour'"))
    code, told = await installed.compare()
    assert code == 2 and "not every server's rooms are listed now" in told
    assert "no difference" not in told

    managed = installed.cfg.identity.managed
    for changed, reason in (
            ({"managed": managed.model_copy(update={"keto_read_url": "http://127.0.0.1:1"})},
             "questions got no answer"),
            ({"managed": managed.model_copy(update={"keto_key_env": "MISSING_KEY"})},
             "nothing compared: the key"),
            ({"backend": "file"}, "nothing compared: people come from identity.toml")):
        cfg = override_config(installed.cfg, {
            "identity": installed.cfg.identity.model_copy(update=changed)})
        monkeypatch.setattr(cli, "_config", lambda _, cfg=cfg: cfg)
        code, told = await installed.compare()
        assert code == 2 and reason in told and "no difference" not in told

    monkeypatch.setattr(cli, "_config", lambda _: installed.cfg)
    monkeypatch.setattr(
        cli, "_database_url", lambda _: "postgresql+asyncpg://nora:nora@127.0.0.1:1/nora")
    code, told = await installed.compare()
    assert code == 2 and "nothing compared: a service did not answer" in told


def _row(told: str, action: str, kind: str) -> list[str]:
    return next(line.split() for line in told.splitlines()
                if line.split()[:2] == [action, kind])
