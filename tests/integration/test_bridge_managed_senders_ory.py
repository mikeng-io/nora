"""With managed identity the bridges' access list says what Nora's record says, read from Postgres
through the role that the release gives the publisher, which can only look."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.admitted_senders import AdmittedSenders, SendersUnreadableError
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.people import ManagedSenders, managed_services
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from tests.integration.managed_ory import keto as keto
from tests.integration.test_bridge_projection_publisher import ACCOUNT_KEY, _launch, _wait_for

GUILD, CHANNEL = "100000000000000777", "100000000000000888"
RELEASE = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
CLOSED, OPEN, ELSEWHERE = "g-closed", "g-open", "g-elsewhere"
#: The file still names somebody everywhere: with managed identity none of it may count.
POLICY = """\
default = "deny"

[dm]
persons = ["file_only"]

[units.family]
primary = true

[units.club]
""" + "".join(f"""
[[conversations]]
platform = "signal"
id = "{room}"
unit = "{unit}"
label = "{room}"
persons = ["file_only"]
""" for room, unit in ((CLOSED, "family"), (OPEN, "family"), (ELSEWHERE, "club"))) + f"""
[[conversations]]
platform = "discord"
guild = "{GUILD}"
unit = "family"
label = "Server"
persons = ["file_only"]
"""


def _say(subject: Any, action: Action, resource: Any, effect: Effect = Effect.ALLOW) -> Statement:
    return Statement(subject=subject, action=action, resource=resource, effect=effect,
                     source=authored())


async def _look_only(url: str) -> str:
    """The role as `ory-provision` makes it: what it may read is taken from the release file."""
    listed = re.search(r"unnest\(ARRAY\[(.*?)\]\) AS readable", RELEASE, re.DOTALL)
    assert listed is not None
    role, tables = f"reader_{uuid4().hex[:8]}", re.findall(r"'(\w+)'", listed.group(1))
    engine = create_sql_engine(url)
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"CREATE ROLE {role} LOGIN PASSWORD 'generated'"))
        for table in tables:
            await conn.execute(sa.text(f"GRANT SELECT ON {table} TO {role}"))
    await engine.dispose()
    return make_url(url).set(username=role, password="generated").render_as_string(  # noqa: S106 — generated
        hide_password=False)


class World:
    def __init__(self, services: Any, senders: ManagedSenders, policy: Any) -> None:
        self.services, self.senders = services, senders
        self.policy, self._changes = policy, 0
        self.look_only = ""

    async def person(self, person_id: str, *platforms: str) -> None:
        for platform in platforms:
            kind = "uuid" if platform == "signal" else "user_id"
            outcome = await self.services.bindings.register(
                person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=person_id),
                account=ManagedAccount(
                    str(uuid4()), person_id, platform,
                    frozenset({Identifier(platform, kind, f"{platform}-{person_id}")}),
                    AccountState.BOUND))
            assert outcome.status is OutcomeStatus.COMPLETE, outcome

    async def grant(self, *add: Statement, release: tuple[Statement, ...] = ()) -> None:
        self._changes += 1
        done = await self.services.statements.change(
            add=add, release=release, operation_id=f"generated-{self._changes}")
        assert done.status is OutcomeStatus.COMPLETE, done
        published = await self.services.authority.publish()
        assert published.status is OutcomeStatus.COMPLETE, published

    async def read(self, platform: str = "signal") -> AdmittedSenders:
        return await self.senders.read(self.policy, platform)


@asynccontextmanager
async def _world(url: str, keto_urls: tuple[str, str], tmp_path: Path):
    path = tmp_path / "policy.toml"
    path.write_text(POLICY)
    policy = load_policy(
        path, channels=StaticChannelDirectory({GUILD: {CHANNEL: "general"}}, threads={}))
    read_url, write_url = keto_urls
    writes = ManagedOryConfig(kratos_admin_url="http://127.0.0.1:1", keto_read_url=read_url,
                              keto_write_url=write_url, timeout_seconds=10.0)
    engine = create_sql_engine(url)
    look_only = await _look_only(url)
    reader = ManagedSenders(create_readonly_sql_engine(look_only))
    async with aiohttp.ClientSession() as session:
        services = managed_services(
            managed=writes, session=session, policy=policy, engine=engine, credentials={})
        try:
            world = World(services, reader, policy)
            world.look_only = look_only
            yield world
        finally:
            await reader.close()
            await services.aclose()
            await engine.dispose()


async def test_the_list_follows_the_managed_grants_and_not_the_files(
        clean_pg_url, keto, tmp_path):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal", "discord")
        await world.person("ben", "signal", "discord")
        await world.person("file_only", "signal", "discord")
        family = unit_address("family")
        ada_direct = _say(Identity("ada"), Action.DIRECT, family)
        ben_everywhere = _say(Identity("ben"), Action.SPEAK, family)
        await world.grant(
            _say(Identity("ada"), Action.SPEAK, room_address("signal", CLOSED)), ada_direct,
            _say(ANYONE, Action.SPEAK, room_address("signal", OPEN)),
            _say(Identity("ada"), Action.SPEAK, space_address("discord", GUILD)), ben_everywhere)

        assert await world.read() == AdmittedSenders(
            rooms={CLOSED: ("signal-ada", "signal-ben"), OPEN: ("*",), ELSEWHERE: ()},
            direct=("signal-ada",))
        # A grant on the whole server reaches the channel that only the listing names.
        assert (await world.read("discord")).rooms == {
            f"{GUILD}/{CHANNEL}": ("discord-ada", "discord-ben")}

        # Taken back; and one person shut out of the open room, which «everybody» cannot say.
        await world.grant(
            _say(Identity("ben"), Action.SPEAK, room_address("signal", OPEN), Effect.DENY),
            release=(ada_direct, ben_everywhere))
        assert await world.read() == AdmittedSenders(
            rooms={CLOSED: ("signal-ada",), OPEN: ("signal-ada", "signal-file_only"),
                   ELSEWHERE: ()}, direct=())


async def test_a_suspended_person_is_left_out_and_a_former_id_counts_as_its_survivor(
        clean_pg_url, keto, tmp_path):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal")
        await world.person("old", "signal")
        await world.person("cy", "signal")
        await world.grant(
            _say(ANYONE, Action.SPEAK, room_address("signal", OPEN)),
            *(_say(Identity(who), Action.DIRECT, unit_address("family")) for who in ("ada", "cy")))
        assert (await world.read()).direct == ("signal-ada", "signal-cy")

        merged = await world.services.bindings.consolidate(survivor="ada", former="old")
        assert merged.status is OutcomeStatus.COMPLETE, merged
        gone = await world.services.bindings.set_lifecycle(
            person_id="cy", lifecycle=PersonLifecycle.SUSPENDED)
        assert gone.status is OutcomeStatus.COMPLETE, gone
        assert await world.read() == AdmittedSenders(
            rooms={CLOSED: (), OPEN: ("signal-ada", "signal-old"), ELSEWHERE: ()},
            direct=("signal-ada", "signal-old"))


async def test_one_person_whose_access_is_changing_does_not_shut_out_the_others(
        clean_pg_url, keto, tmp_path):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal")
        await world.person("ben", "signal")
        await world.grant(*(_say(Identity(who), Action.SPEAK, room_address("signal", CLOSED))
                            for who in ("ada", "ben")))
        held = await world.services.bindings.hold_identity(
            person_id="ben", operation_id="generated-link")
        assert held.status is OutcomeStatus.COMPLETE
        assert (await world.read()).rooms[CLOSED] == ("signal-ada",)


async def test_grants_that_cannot_be_read_raise_and_the_publishers_role_cannot_write(
        clean_pg_url, keto, tmp_path):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal")
        await world.read()
        role = make_url(world.look_only).username
        owner = world.services.bindings._engine
        async with owner.begin() as conn:  # as on an installation that was never given this right
            await conn.execute(sa.text(f"REVOKE SELECT ON access_statement FROM {role}"))  # noqa: S608 — generated
        with pytest.raises(SendersUnreadableError):
            await world.read()
        async with owner.begin() as conn:
            await conn.execute(sa.text(f"GRANT SELECT ON access_statement TO {role}"))
        await world.read()
        # Two locks, because a session may lift the first: read-only, and no right to write or
        # to read anything that was said.
        for statement in ("DELETE FROM managed_person", "SELECT body FROM messages"):
            with pytest.raises(sa.exc.DBAPIError, match="permission denied"):
                async with world.senders._engine.connect() as conn:
                    await conn.execute(sa.text("SET SESSION default_transaction_read_only = off"))
                    await conn.commit()
                    await conn.execute(sa.text(statement))


async def test_the_publishers_own_process_writes_the_managed_list(
        clean_pg_url, keto, tmp_path, example_config_path, monkeypatch):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal")
        await world.grant(
            _say(Identity("ada"), Action.SPEAK, room_address("signal", CLOSED)),
            _say(Identity("ada"), Action.DIRECT, unit_address("family")))
        (tmp_path / "identity.toml").write_text('[persons.file_only]\nname = "File"\n')
        example_config_path.write_text(
            re.sub(r'(?m)^account_key = "signal-.*"$', f'account_key = "{ACCOUNT_KEY}"',
                   example_config_path.read_text())
            + """
[identity]
backend = "managed"

[identity.managed]
kratos_admin_url = "http://127.0.0.1:1"
keto_read_url = "http://127.0.0.1:1"
keto_write_url = "http://127.0.0.1:1"
""")
        monkeypatch.setenv("NORA_ACCESS_DATABASE_URL", world.look_only)
        process, target = _launch(tmp_path)
        try:
            await asyncio.to_thread(
                _wait_for, target.exists, timeout=60.0, what="the list", proc=process)
        finally:
            process.terminate()
            process.communicate(timeout=20)
        written = json.loads(target.read_text())
        assert "access_unknown" not in written, written
        assert written["dm_allowed_senders"] == ["signal-ada"]
        assert written["room_receipt_senders"] == {
            CLOSED: ["signal-ada"], OPEN: [], ELSEWHERE: []}


async def test_the_publishers_role_learns_who_waits_and_who_claimed_and_no_more(
        clean_pg_url, keto, tmp_path):
    async with _world(clean_pg_url, keto, tmp_path) as world:
        await world.person("ada", "signal", "telegram")
        await world.person("ben", "signal")
        await world.grant(_say(Identity("ben"), Action.DIRECT, unit_address("family")))
        shut = await world.read()
        assert (shut.link_until, shut.unlink, shut.direct) == (None, (), ("signal-ben",))

        bindings = world.services.bindings
        [account] = [a for a in await bindings.bound_accounts(("ada",)) if a.platform == "signal"]
        until = datetime.now(UTC) + timedelta(minutes=5)
        wait = OperationRecord(
            "wait-1", "first_account_wait", OperationJournalState.PENDING, MappingProxyType({}),
            snapshot=MappingProxyType({"person_id": "eve", "until": until.isoformat()}))
        claimed = OperationRecord(
            "claim-1", "claim_first_account", OperationJournalState.COMPLETE, MappingProxyType({}),
            snapshot=MappingProxyType({"person_id": "ada", "account_id": account.account_id}))
        for record in (wait, claimed):
            await bindings.record_operation(record)
        said = await world.read()
        assert (said.link_until, said.unlink, said.direct) == (
            until, ("signal-ada",), ("signal-ben",))
        there = await world.read("telegram")
        assert (there.link_until, there.unlink) == (until, ())

        # The journal itself says far more than a bridge is to know.
        with pytest.raises(sa.exc.DBAPIError, match="permission denied"):
            async with world.senders._engine.connect() as conn:
                await conn.execute(sa.text("SELECT snapshot FROM managed_operation"))
        role = make_url(world.look_only).username
        async with bindings._engine.begin() as conn:
            await conn.execute(sa.text(f"REVOKE SELECT ON first_account_door FROM {role}"))  # noqa: S608 — generated
        assert await world.read() == shut, "an unread wait turned everybody else away"
        async with bindings._engine.begin() as conn:
            await conn.execute(sa.text(f"GRANT SELECT ON first_account_door TO {role}"))

        await bindings.revoke_binding(account=Identifier("signal", "uuid", "signal-ada"))
        await bindings.update_operation(replace(wait, state=OperationJournalState.COMPLETE))
        assert await world.read() == shut
