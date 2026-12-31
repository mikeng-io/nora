"""The custody of outside credentials over Postgres, each process with a login of its own: what the
door and the main process may each do, a rotation, the record, and where a value is never found."""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.credentials import (
    AlreadyGivenError,
    CandidateWaitingError,
    CredentialActor,
    MasterKeyError,
    NoCredentialError,
    SealBrokenError,
    SecretValue,
)
from nora.infra.credentials import FileMasterKey, make_master_key
from nora.infra.sql.credentials import CredentialCustody, CredentialDoor
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config, sync_url_for
from nora.obs.tracing import root_span

pytestmark = pytest.mark.integration

VALUE = "planted-credential-5b1e77"
ASKER = CredentialActor(person_id="alice")
BRIDGE = CredentialActor(process="telegram-bridge")
MAIN = CredentialActor(process="main")
TELEGRAM = ("telegram", "bot-token")
TABLES = ("connection", "credential", "credential_event")


def _key(directory: Path, name: str) -> FileMasterKey:
    make_master_key(directory / name)
    return FileMasterKey.read(directory / name)


def _as_login(url: str, login: str) -> str:
    return make_url(url).set(username=login, password="made-up").render_as_string(  # noqa: S106
        hide_password=False)


@dataclass
class World:
    owner: AsyncEngine
    door_login: AsyncEngine
    main_login: AsyncEngine
    names: dict[str, str]
    key: FileMasterKey
    door: CredentialDoor
    custody: CredentialCustody

    async def sql(self, statement: str, **values: Any) -> list[Any]:
        async with self.owner.begin() as conn:
            result = await conn.execute(sa.text(statement), values)
            return list(result.all()) if result.returns_rows else []

    async def give(self, value: str, *, service: str = "telegram", name: str = "bot-token",
                   door: CredentialDoor | None = None) -> str:
        version = f"operation-{uuid4().hex}"
        # As the owner: that the door's role can only ask is another test's.
        await self.sql("INSERT INTO managed_operation (operation_id, kind, state) "
                       "VALUES (:id, 'give_credential', 'complete')", id=version)
        await (door or self.door).give_credential(service, name, SecretValue(value),
                                       operation_id=version, by=ASKER)
        return version

    async def in_use(self, value: str, **place: str) -> str:
        version = await self.give(value, **place)
        await self.custody.replace_credential(
            place.get("service", "telegram"), place.get("name", "bot-token"),
            version=version, by=MAIN)
        return version

    async def used(self, service: str = "telegram", name: str = "bot-token") -> str:
        opened = await self.custody.open_credential(service, name, by=BRIDGE)
        return opened.value.reveal()

    async def record(self) -> list[tuple[Any, ...]]:
        return [tuple(row) for row in await self.sql(
            "SELECT act, person_id, process, failure FROM credential_event ORDER BY id")]


@pytest.fixture
async def world(clean_pg_url: str, tmp_path: Path) -> AsyncIterator[World]:
    owner = create_sql_engine(clean_pg_url)
    names = {part: f"{part}_{uuid4().hex[:12]}" for part in ("door", "main", "bridge")}
    engines = {}
    async with owner.begin() as conn:
        for part, login in names.items():
            await conn.execute(sa.text(f"CREATE ROLE {login} LOGIN PASSWORD 'made-up'"))
            engines[part] = create_sql_engine(_as_login(clean_pg_url, login))
        await conn.execute(sa.text(f"GRANT nora_credential_door TO {names['door']}"))
        await conn.execute(sa.text(f"GRANT nora_credential_opener TO {names['main']}"))
    key = _key(tmp_path, "master")
    try:
        yield World(
            owner, engines["door"], engines["main"], names, key,
            CredentialDoor(engines["door"], instance="nora",
                           key=key.public_half),
            CredentialCustody(engines["main"], instance="nora", keys=[key]))
    finally:
        for engine in engines.values():
            await engine.dispose()
        async with owner.begin() as conn:
            for login in names.values():
                await conn.execute(sa.text(f"DROP ROLE {login}"))
        await owner.dispose()


async def _refused(engine: AsyncEngine, statement: str) -> None:
    with pytest.raises(DBAPIError) as refused:
        async with engine.begin() as conn:
            await conn.execute(sa.text(statement))
    assert getattr(refused.value.orig, "sqlstate", None) == "42501", statement


async def test_a_new_one_stands_beside_the_one_in_use_until_it_was_tried(world: World) -> None:
    old = await world.in_use("first-token")
    new = await world.give("second-token")
    assert await world.used() == "first-token"
    tried = await world.custody.open_credential(*TELEGRAM, state="candidate", by=MAIN)
    assert (tried.version, tried.value.reveal()) == (new, "second-token")

    await world.custody.replace_credential(*TELEGRAM, version=new, by=MAIN)
    used = await world.custody.open_credential(*TELEGRAM, by=BRIDGE)
    assert (used.version, used.value.reveal()) == (new, "second-token")
    assert await world.sql("SELECT 1 FROM credential WHERE operation_id = :old", old=old) == []


async def test_one_that_failed_goes_and_the_one_in_use_stays(world: World) -> None:
    await world.in_use("first-token")
    wrong = await world.give("wrong-token")
    await world.custody.remove_credential(*TELEGRAM, version=wrong, by=MAIN, turned_away=True)
    with pytest.raises(NoCredentialError):
        await world.custody.replace_credential(*TELEGRAM, version=wrong, by=MAIN)
    with pytest.raises(NoCredentialError):
        await world.custody.open_credential(*TELEGRAM, state="candidate", by=MAIN)
    assert await world.used() == "first-token"


async def test_only_the_version_that_was_tried_is_put_in_use(world: World) -> None:
    tried = await world.give("tried-token")
    await world.custody.remove_credential(*TELEGRAM, version=tried, by=MAIN)
    await world.give("never-tried-token")
    with pytest.raises(NoCredentialError):
        await world.custody.replace_credential(*TELEGRAM, version=tried, by=MAIN)
    with pytest.raises(NoCredentialError):
        await world.custody.open_credential(*TELEGRAM, by=BRIDGE)


async def test_a_second_candidate_waits_for_the_first_and_there_is_never_a_second_active_one(
    world: World,
) -> None:
    await world.in_use("first-token")
    await world.give("second-token")
    with pytest.raises(CandidateWaitingError):
        await world.give("third-token")
    assert (await world.record())[-1] == ("give", "alice", None, "waiting")
    # Not even the tables' owner makes a second active one.
    with pytest.raises(DBAPIError) as refused:
        await world.sql("UPDATE credential SET state = 'active' WHERE state = 'candidate'")
    assert getattr(refused.value.orig, "sqlstate", None) == "23505"


async def test_giving_the_same_again_after_a_lost_reply_leaves_the_one_in_use(
    world: World,
) -> None:
    version = await world.in_use(VALUE)
    with pytest.raises(AlreadyGivenError):
        await world.door.give_credential(*TELEGRAM, SecretValue(VALUE), operation_id=version,
                                         by=ASKER)
    assert (await world.record())[-1] == ("give", "alice", None, "already_given")
    with pytest.raises(NoCredentialError):
        await world.custody.remove_credential(*TELEGRAM, version=version, by=MAIN,
                                              turned_away=True)
    assert await world.used() == VALUE


async def test_a_version_is_given_once_also_after_it_was_turned_away(world: World) -> None:
    """A retry that comes late brings nothing back, and one that comes early is no second one."""
    version = await world.give("wrong-token")

    async def again() -> None:
        await world.door.give_credential(*TELEGRAM, SecretValue("wrong-token"),
                                         operation_id=version, by=ASKER)

    with pytest.raises(AlreadyGivenError):
        await again()
    await world.custody.remove_credential(*TELEGRAM, version=version, by=MAIN, turned_away=True)
    with pytest.raises(AlreadyGivenError):
        await again()
    assert not await world.sql("SELECT 1 FROM credential")


async def test_a_hostile_door_cannot_have_the_one_in_use_removed(world: World) -> None:
    await world.in_use(VALUE)
    async with world.door_login.connect() as conn:
        read = await conn.scalar(sa.text("SELECT max(version) FROM credential_event"))

    async def add() -> None:
        async with world.door_login.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO credential (service, name, sealed_value, sealed_data_key, "
                "master_key_id, operation_id) VALUES ('telegram', 'bot-token', '', '', '', :id)"),
                {"id": read})

    with pytest.raises(DBAPIError) as refused:
        await add()
    assert getattr(refused.value.orig, "sqlstate", None) == "23505"
    # Had it stood there, turning it away would still have removed no more than it.
    await world.sql("ALTER TABLE credential DROP CONSTRAINT credential_version_key")
    await add()
    await world.custody.remove_credential(*TELEGRAM, version=str(read), by=MAIN, turned_away=True)
    assert await world.used() == VALUE


async def test_a_replacement_holds_nothing_while_it_waits_for_the_one_in_use(
    world: World,
) -> None:
    """A change of the master key locks them in the same order, so neither waits for the other."""
    await world.in_use("first-token")
    new = await world.give("second-token")
    locked = "SELECT 1 FROM credential WHERE state = :state FOR UPDATE NOWAIT"
    async with world.owner.begin() as rotation:
        await rotation.execute(sa.text(locked), {"state": "active"})
        replacing = asyncio.create_task(
            world.custody.replace_credential(*TELEGRAM, version=new, by=MAIN))
        async with asyncio.timeout(20):
            while not await world.sql(  # noqa: ASYNC110 — only the server knows that it waits
                    "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock'"):
                await asyncio.sleep(0.01)
        await rotation.execute(sa.text(locked), {"state": "candidate"})
    await replacing
    assert await world.used() == "second-token"


@pytest.mark.parametrize("moved", ["service", "name", "version", "instance", "changed"])
async def test_a_row_that_was_moved_or_changed_does_not_open(world: World, moved: str) -> None:
    version = await world.in_use(VALUE)
    custody, place = world.custody, TELEGRAM
    if moved == "instance":
        custody = CredentialCustody(world.main_login, instance="mira", keys=[world.key])
    elif moved == "changed":
        await world.sql("UPDATE credential SET sealed_value = "
                        "set_byte(sealed_value, 20, get_byte(sealed_value, 20) # 1)")
    elif moved == "version":
        other = f"operation-{uuid4().hex}"
        await world.sql("INSERT INTO managed_operation (operation_id, kind, state) "
                        "VALUES (:id, 'x', 'complete')", id=other)
        await world.sql("UPDATE credential SET operation_id = :id", id=other)
    elif moved == "name":
        await world.sql("UPDATE credential SET name = 'app-key'")
        place = ("telegram", "app-key")
    else:
        await world.sql("INSERT INTO connection (service, operation_id) VALUES ('discord', :id)",
                        id=version)
        await world.sql("UPDATE credential SET service = 'discord'")
        place = ("discord", "bot-token")
    with pytest.raises(SealBrokenError):
        await custody.open_credential(*place, by=BRIDGE)
    assert (await world.record())[-1] == ("open", None, "telegram-bridge", "seal")


async def test_without_its_master_key_nothing_opens(world: World, tmp_path: Path) -> None:
    await world.in_use(VALUE)
    stranger = CredentialCustody(world.main_login, instance="nora",
                                 keys=[_key(tmp_path, "stranger")])
    with pytest.raises(MasterKeyError):
        await stranger.open_credential(*TELEGRAM, by=BRIDGE)
    assert (await world.record())[-1] == ("open", None, "telegram-bridge", "master_key")
    with pytest.raises(MasterKeyError):
        CredentialCustody(world.main_login, instance="nora", keys=[])


async def test_the_door_adds_a_candidate_and_reads_no_row(world: World) -> None:
    await world.in_use(VALUE)
    await world.give("next-token")  # the same login may add
    for statement in (
        "SELECT * FROM credential", "SELECT sealed_value FROM credential",
        "SELECT count(*) FROM credential", "SELECT service FROM credential",
        "UPDATE credential SET master_key_id = 'x'", "DELETE FROM credential",
        "INSERT INTO credential (service, name, state, sealed_value, sealed_data_key, "
        "master_key_id, operation_id) VALUES ('telegram', 'x', 'active', '', '', '', '')",
        "INSERT INTO credential (service, name, sealed_value, sealed_data_key, master_key_id, "
        "operation_id) VALUES ('telegram', 'x', '', '', '', '') RETURNING sealed_value",
        "UPDATE connection SET account_key = 'mine'",
        "INSERT INTO connection (service, account_key, operation_id) VALUES ('x', 'mine', '')",
        "SET ROLE nora_credential_opener",
    ):
        await _refused(world.door_login, statement)


async def test_the_main_process_rewrites_no_sealed_value_and_adds_only_a_candidate(
    world: World,
) -> None:
    await world.in_use(VALUE)
    await world.give("next-token", door=CredentialDoor(
        world.main_login, instance="nora", key=world.key.public_half))
    assert [row.state for row in await world.sql(
        "SELECT state FROM credential ORDER BY state")] == ["active", "candidate"]
    assert await world.used() == VALUE
    for statement in (
        "UPDATE credential SET sealed_value = ''", "UPDATE credential SET operation_id = ''",
        "INSERT INTO credential (service, name, sealed_value, sealed_data_key, master_key_id, "
        "operation_id, state) VALUES ('telegram', 'x', '', '', '', '', 'active')",
    ):
        await _refused(world.main_login, statement)


async def test_a_login_without_a_role_reaches_none_of_it(
    world: World, clean_pg_url: str,
) -> None:
    bridge = create_sql_engine(_as_login(clean_pg_url, world.names["bridge"]))
    for table in TABLES:
        await _refused(bridge, f"SELECT 1 FROM {table}")  # noqa: S608 — this module's names


async def test_the_record_says_what_happened_and_nobody_changes_it(world: World) -> None:
    first = await world.in_use(VALUE)
    await world.custody.open_credential(*TELEGRAM, by=BRIDGE)
    wrong = await world.give("wrong-token")
    await world.custody.remove_credential(*TELEGRAM, version=wrong, by=MAIN, turned_away=True)
    await world.custody.remove_credential(*TELEGRAM, version=first, by=ASKER)
    assert await world.record() == [
        ("give", "alice", None, None), ("replace", None, "main", None),
        ("open", None, "telegram-bridge", None), ("give", "alice", None, None),
        ("refuse", None, "main", None), ("remove", "alice", None, None)]
    door, main = world.names["door"], world.names["main"]
    assert [row.written_by for row in await world.sql(
        "SELECT written_by FROM credential_event ORDER BY id")] == [
            door, main, main, door, main, main]

    for engine in (world.door_login, world.main_login, world.owner):
        for statement in ("UPDATE credential_event SET process = 'x'",
                          "DELETE FROM credential_event", "TRUNCATE credential_event"):
            await _refused(engine, statement)
    for engine in (world.door_login, world.main_login):
        for column, forged in (("written_by", "'x'"), ("recorded_at", "now()")):
            forgery = (f"INSERT INTO credential_event (service, name, version, act, process, {column}) "  # noqa: S608, E501
                       f"VALUES ('t', 'n', 'v', 'open', 'x', {forged})")
            await _refused(engine, forgery)
        await _refused(engine, "ALTER TABLE credential_event DISABLE TRIGGER USER")


async def test_an_opening_that_cannot_be_recorded_gives_no_value(world: World) -> None:
    await world.in_use(VALUE)
    await world.sql("REVOKE ALL ON credential_event FROM nora_credential_opener")
    with pytest.raises(DBAPIError):
        await world.custody.open_credential(*TELEGRAM, by=BRIDGE)


async def test_a_rotation_keeps_every_value_readable_and_touches_none(
    world: World, tmp_path: Path,
) -> None:
    given = {("telegram", "bot-token"): "one", ("discord", "bot-token"): "two",
             ("search", "key"): "three"}
    for (service, name), value in given.items():
        await world.in_use(value, service=service, name=name)
    await world.give("waiting")
    stored = "SELECT service, name, state, sealed_value FROM credential ORDER BY 1, 2, 3"
    before = await world.sql(stored)

    new = _key(tmp_path, "new")
    both = CredentialCustody(world.main_login, instance="nora", keys=[new, world.key])
    before_it_is_done = await both.open_credential(*TELEGRAM, by=BRIDGE)
    assert before_it_is_done.value.reveal() == "one"
    assert await both.relock_credentials(by=MAIN) == 4
    assert await both.relock_credentials(by=MAIN) == 0
    assert await world.sql(stored) == before

    after = CredentialCustody(world.main_login, instance="nora", keys=[new])
    for place, value in given.items():
        assert (await after.open_credential(*place, by=MAIN)).value.reveal() == value
    waiting = await after.open_credential(*TELEGRAM, state="candidate", by=MAIN)
    assert waiting.value.reveal() == "waiting"
    with pytest.raises(MasterKeyError):
        await world.custody.open_credential(*TELEGRAM, by=BRIDGE)


async def test_a_rotation_that_cannot_finish_changes_nothing(
    world: World, tmp_path: Path,
) -> None:
    await world.in_use("one", service="discord")
    await world.in_use("two")
    await world.sql("UPDATE credential SET sealed_data_key = "
                    "set_byte(sealed_data_key, 40, get_byte(sealed_data_key, 40) # 1) "
                    "WHERE service = 'telegram'")
    both = CredentialCustody(world.main_login, instance="nora",
                             keys=[_key(tmp_path, "new"), world.key])
    with pytest.raises(SealBrokenError, match="bot-token of telegram"):
        await both.relock_credentials(by=MAIN)
    assert (await world.record())[-1] == ("relock", None, "main", "seal")
    assert await world.used("discord") == "one"


@pytest.mark.before_the_drop
async def test_going_back_and_up_again_gives_the_roles_their_rights(
    world: World, clean_pg_url: str,
) -> None:
    config = alembic_config(sync_url_for(clean_pg_url))
    await asyncio.to_thread(command.downgrade, config, "0224_source_health_stretch")
    assert await world.sql("SELECT 1 FROM pg_tables WHERE tablename = ANY(:names)",
                           names=list(TABLES)) == []
    await asyncio.to_thread(command.upgrade, config, "0225_credential_custody")
    await world.in_use(VALUE)
    assert await world.used() == VALUE
    await _refused(world.door_login, "SELECT 1 FROM credential")


async def _all_text(world: World) -> str:
    """Every row of every table as text, bytes in hex and as they are."""
    tables = [row[0] for row in await world.sql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    rows = [str(row[0]) for table in tables
            for row in await world.sql(f'SELECT t::text FROM "{table}" t')]  # noqa: S608
    return "\n".join(rows)


async def test_a_value_is_found_nowhere_but_in_the_hands_of_who_opened_it(
    world: World, clean_pg_url: str, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    exported_spans: Any,
) -> None:
    errors: list[str] = []
    seen: list[str] = []
    watcher = psycopg.connect(sync_url_for(clean_pg_url).replace("+psycopg", ""), autocommit=True)

    def watch(_conn: Any, _cursor: Any, _statement: Any, parameters: Any, *_rest: Any) -> None:
        """What the server shows of the others at each statement, and what was sent with it."""
        seen.append(repr(parameters))
        seen.extend(str(row[0]) for row in watcher.execute(
            "SELECT query FROM pg_stat_activity WHERE datname = current_database()"))

    for engine in (world.door_login, world.main_login):
        sa.event.listen(engine.sync_engine, "after_cursor_execute", watch)

    async def fails(work: Any) -> None:
        with pytest.raises(Exception) as raised:
            await work
        errors.append("".join(traceback.format_exception(raised.value)) + repr(raised.value))
        if (cause := raised.value.__context__) is not None:
            errors.append(repr(cause) + str(vars(cause)))

    marker = "log-marker-19ad"
    caplog.set_level(logging.DEBUG, logger="sqlalchemy")  # it keeps itself quiet otherwise
    with caplog.at_level(logging.DEBUG), root_span("credentials.test", marker=marker):
        logging.getLogger("nora.test").info(marker)
        first = await world.in_use(VALUE)
        opened = await world.custody.open_credential(*TELEGRAM, by=BRIDGE)
        logging.getLogger("nora.test").info("%s %r", opened, opened)
        await world.give(VALUE)
        await fails(world.give(VALUE))
        await fails(world.door.give_credential(*TELEGRAM[:1], "other", SecretValue(VALUE),
                                    operation_id="no-such-operation", by=ASKER))
        await fails(CredentialCustody(world.main_login, instance="mira", keys=[world.key])
                    .open_credential(*TELEGRAM, by=BRIDGE))
        await CredentialCustody(world.main_login, instance="nora", keys=[
            _key(tmp_path, "new"), world.key]).relock_credentials(by=MAIN)
        await world.custody.remove_credential(*TELEGRAM, version=first, by=MAIN)
    assert opened.value.reveal() == VALUE

    watcher.close()
    activity = "\n".join(seen)
    spans = "\n".join(f"{span.name} {dict(span.attributes)} "
                      f"{[(event.name, dict(event.attributes)) for event in span.events]}"
                      for span in exported_spans.get_finished_spans())
    logs = "\n".join([caplog.text, *(repr(vars(record)) for record in caplog.records)])
    stored = await _all_text(world)
    # Each place is shown to hold what was written there, or its silence would say nothing.
    for where, shown in ((activity, "INSERT INTO credential "), (spans, marker),
                         (logs, marker), (logs, "INSERT INTO credential "),
                         (stored, "telegram"), ("\n".join(errors), "still being tried")):
        assert shown in where
        assert VALUE not in where and VALUE.encode().hex() not in where
    assert len(errors) >= 3
    # History keeps other tables' rows, and none of these, sealed or not.
    kept = {row[0] for row in await world.sql("SELECT DISTINCT table_name FROM row_history")}
    assert "managed_operation" in kept and not kept & set(TABLES)
