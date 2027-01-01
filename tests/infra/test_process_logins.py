"""`nora auth database-logins` and `nora auth master-key` over a real database: what each process's
own login may do, and that neither command replaces what is there."""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from nora.__main__ import build_parser
from nora.config.custody import CustodyConfig
from nora.infra.credentials import FileMasterKey
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.process_logins import PROCESSES, make_process_logins
from nora.infra.sql.schema_credentials import (
    CONNECTION,
    CREDENTIAL,
    CREDENTIAL_EVENT,
    HOST_CONNECTION,
)
from tests.process_logins import own_logins

ROWS = ("SELECT", "INSERT", "UPDATE", "DELETE")
WITHHELD = tuple(table.name for table in (
    CONNECTION, CREDENTIAL, CREDENTIAL_EVENT, HOST_CONNECTION))
READ_ONLY = ("row_history", "alembic_version")
#: What each may do to a whole row of the audit log. The rest it may to some columns only.
ADDED_TO = {"audit_log_target": {"SELECT", "INSERT"}, "audit_log_count": {"SELECT", "INSERT"},
            "audit_log_usage": {"SELECT", "INSERT"}, "audit_log": {"SELECT"},
            "service_instance": {"SELECT"}}
#: What the two doors ask for and the main process carries out; everybody may look. The public
#: door adds to the last two by some columns only (test_setting_writers.py).
ASKED_FOR = {
    "main": {"managed_operation": {"INSERT", "UPDATE"}, "setting": {"INSERT", "UPDATE", "DELETE"},
             "setting_request": {"INSERT", "UPDATE"}, "feature_change": {"INSERT"}},
    "door": {"managed_operation": {"INSERT", "UPDATE"}, "setting": set(),
             "setting_request": set(), "feature_change": set()},
}
NOTHING: dict[str, set[str]] = {table: set() for table in ASKED_FOR["main"]}


@pytest.fixture
def logins(clean_pg_url: str) -> Iterator[dict[str, str]]:
    with own_logins(clean_pg_url) as made:
        yield made


def _rows(url: str, statement: str) -> list[tuple]:
    with psycopg.connect(listen_dsn(url), autocommit=True) as conn:
        cursor = conn.execute(statement.encode())
        return cursor.fetchall() if cursor.description else []


def _database(logins: dict[str, str]) -> str:
    return make_url(logins["main"]).database or ""


@pytest.mark.parametrize("process", PROCESSES)
def test_a_process_works_with_every_row_but_the_history_and_the_custody(process, logins) -> None:
    rights: dict[str, set[str]] = {}
    for table, right, has in _rows(logins[process], """
            SELECT tablename, right_, has_table_privilege(format('public.%I', tablename), right_)
              FROM pg_tables, unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE']) right_
             WHERE schemaname = 'public'"""):
        rights.setdefault(table, set()).update({right} if has else ())
    narrow = {table: rights.pop(table)
              for table in (*WITHHELD, *READ_ONLY, *ADDED_TO, *NOTHING)}
    assert len(rights) > 50
    assert {table for table, held in rights.items() if held != set(ROWS)} == set()
    assert [narrow[table] for table in READ_ONLY] == [{"SELECT"}, {"SELECT"}]
    assert {table: narrow[table] for table in ADDED_TO} == ADDED_TO
    assert {table: narrow[table] for table in NOTHING} == {
        table: {"SELECT"} | held for table, held in ASKED_FOR.get(process, NOTHING).items()}
    of_custody = {
        "main": {"connection": {"SELECT"}, "credential": {"SELECT", "DELETE"},
                 "credential_event": {"SELECT"}, "host_connection": set(ROWS)},
        "door": {"connection": {"SELECT"}, "credential": set(),
                 "credential_event": {"SELECT"}, "host_connection": {"SELECT"}},
    }
    assert {table: narrow[table] for table in WITHHELD} == of_custody.get(
        process, {table: set() for table in WITHHELD})
    for refused in ("CREATE TABLE made (id int)", f"CREATE ROLE {_database(logins)}_more",
                    "TRUNCATE messages",
                    "ALTER TABLE messages DISABLE TRIGGER ALL"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _rows(logins[process], refused)


def test_a_table_a_later_migration_adds_is_there_for_each_process(clean_pg_url, logins) -> None:
    _rows(clean_pg_url, "CREATE TABLE later (id serial, said text)")
    _rows(logins["presence"], "INSERT INTO later (said) VALUES ('here')")
    assert _rows(logins["door"], "SELECT said FROM later") == [("here",)]


def test_only_the_owner_writes_without_leaving_history(clean_pg_url, logins) -> None:
    def kept(url: str, subject: str) -> list[tuple]:
        with psycopg.connect(listen_dsn(url)) as conn:
            conn.execute("SET LOCAL nora.row_history = 'off'")
            conn.execute("INSERT INTO analytics_watermark (deriver_name, subject_id) "
                         "VALUES ('generated', %s)", (subject,))
            conn.execute("DELETE FROM analytics_watermark WHERE subject_id = %s", (subject,))
        rows = _rows(clean_pg_url, "SELECT row_key->>'subject_id', op FROM row_history "
                                   "WHERE table_name = 'analytics_watermark' ORDER BY id")
        return [(op,) for whose, op in rows if whose == subject]

    assert kept(clean_pg_url, "of-the-owner") == []
    for process in ("main", "door", "analytics"):
        assert kept(logins[process], process) == [("insert",), ("delete",)]


def test_a_login_connects_where_the_database_is_closed_to_everybody(clean_pg_url, logins) -> None:
    database = make_url(clean_pg_url).database
    _rows(clean_pg_url, f'REVOKE CONNECT ON DATABASE "{database}" FROM PUBLIC')
    assert _rows(logins["analytics"], "SELECT current_user") == [(f"{database}_analytics",)]


async def test_the_command_prints_each_address_once_and_replaces_none_unasked(
    clean_pg_url, example_config_path, capsys, caplog,
) -> None:
    async def run(*more: str) -> int:
        args = build_parser().parse_args(
            ["auth", "database-logins", "--config", str(example_config_path), *more])
        return await args.func(args)

    caplog.set_level("DEBUG")
    with own_logins(clean_pg_url) as before:
        assert await run() == 1
        told = capsys.readouterr()
        assert told.out == "" and "--renew" in told.err
        assert _rows(before["door"], "SELECT 1") == [(1,)]

        assert await run("--renew") == 0
        told = capsys.readouterr()
        lines = dict(line.split(" = ") for line in told.out.splitlines())
        assert set(lines) == {f"NORA_{process.upper()}_DATABASE_URL" for process in PROCESSES}
        address = lines["NORA_DOOR_DATABASE_URL"].strip('"')
        assert _rows(address, "SELECT 1") == [(1,)]
        with pytest.raises(psycopg.OperationalError):
            _rows(before["door"], "SELECT 1")
        password = make_url(address).password
        assert password not in told.err + caplog.text


def test_a_login_that_may_not_make_logins_makes_none(clean_pg_url, logins) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        make_process_logins(logins["main"], renew=True)
    assert _rows(logins["door"], "SELECT 1") == [(1,)]


async def test_the_master_key_is_written_for_its_owner_alone_and_never_replaced(
    tmp_path: Path, capsys,
) -> None:
    file = tmp_path / "master-key"
    args = build_parser().parse_args(["auth", "master-key", str(file)])
    assert await args.func(args) == 0
    told = capsys.readouterr()
    public = told.out.removeprefix("public_key ").strip()
    assert file.stat().st_mode & 0o777 == 0o600
    settings = CustodyConfig(instance="nora", public_key=public, master_key_file=file)
    assert FileMasterKey.read(file).public_half.text == settings.public_key
    assert len(base64.b64decode(public)) == 32
    assert file.read_text().splitlines()[1] not in told.out + told.err

    kept = file.read_bytes()
    assert await args.func(args) == 1
    assert file.read_bytes() == kept
    assert "not touched" in capsys.readouterr().err


def test_compose_gives_each_process_its_own_address_and_todays_until_one_is_set() -> None:
    root = Path(__file__).resolve().parents[2]
    text = "".join((root / name).read_text() for name in (
        "docker-compose.yml", "deploy/telegram-bridge/compose.yaml"))
    given = re.findall(r"\bDATABASE_URL(?:=|: )(.+)", text)
    named = {line.partition(":-")[0]: line.partition(":-")[2] for line in given}
    assert set(named) == {f"${{NORA_{process.upper()}_DATABASE_URL" for process in PROCESSES}
    assert len(given) == len(PROCESSES)
    assert all(today.startswith("postgresql+asyncpg://nora:${POSTGRES_PASSWORD:?")
               for today in named.values())
