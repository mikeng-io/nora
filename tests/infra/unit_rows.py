# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""One made-up row in every table of the schema for each of several units, so that a test of what
belongs to a unit covers a table from the day it is added."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.computer import computer_unit_scope
from nora.domain.resource_registry import room_address
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.unit_tables import ERASED, LOOSENED
from tests.conftest import _pg_database

#: Who somebody is, wherever a column says it: the same person is in every unit, and is called as
#: the one that goes is.
PERSON = "wedding"
_PEOPLE = {"person_id", "person", "subject_id", "sender_id", "created_by", "requester_person_id"}
#: Tables whose rows outlive the unit, so that no words in them are its own.
_SHARED = {"source_health", "model_call", "managed_operation", "config_revision"}
SHARED_WORDS = "words-of-nobody"
#: Tables whose rows keep every rule of theirs: an erasing changes some that stay, or finds them by
#: a word that a rule allows.
RULED = {*LOOSENED, "access_statement", "audit_log", "resource", "rollup_fold_state"}
_AT = "2026-01-02T03:04:05+00:00"


def sha(word: str) -> str:
    return hashlib.sha256(word.encode()).hexdigest()


@dataclass(frozen=True)
class MadeUnit:
    """What a made-up unit is called, and all that its rows say. `at` tells rows of it apart."""

    key: str
    at: int

    @property
    def id(self) -> str:
        """Its own in the registry; the one room and the one server it has are called so too."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, self.key))

    @property
    def chat(self) -> str:
        return f"chat-{self.key}."

    @property
    def words(self) -> str:
        return f"words-of-{self.key}."

    @property
    def guild(self) -> str:
        return f"guild-{self.key}."

    @property
    def picture(self) -> str:
        return sha(f"picture-{self.key}")

    @property
    def entry(self) -> str:
        """Its entry of the audit log, whose id begins with a time."""
        return f"01900000-0000-7000-8000-{self.at:012}"

    def in_row(self, row: str) -> bool:
        """Whether a row says anything of the unit; that a person is called so does not count."""
        said = json.dumps(_without_people(json.loads(row)))
        return any(mark in said for mark in (
            f'"{self.key}"', self.chat, self.words, self.guild, self.picture, self.id,
            self.entry))

    def value(self, table: str, column: str, kind: str) -> Any:
        """What stands in one column, by its name first and else by its type."""
        if (table, column) == ("managed_operation", "id") or (
                column == "operation_id" and kind == "uuid"):
            return str(uuid.uuid5(uuid.NAMESPACE_URL, f"operation-{self.at}"))
        if table in _RULED and column in _RULED[table]:
            return _RULED[table][column]
        named = _named(self, table, column)
        if named is not None:
            return named
        if kind in ("text", "varchar", "bpchar"):
            if column in _PEOPLE:
                return PERSON
            if table in _SHARED:
                return SHARED_WORDS
            return self.picture if "sha256" in column or column == "blob_key" else self.words
        if kind == "uuid":
            return self.id
        if kind in ("int4", "int8", "int2", "numeric", "float8", "float4"):
            return self.at
        if kind in ("_text", "_int4", "_int8", "_uuid"):
            return [self.value(table, "", kind[1:])]
        if kind in ("jsonb", "json"):
            return {} if table in _SHARED else {
                "words": self.words, "room": f"signal:{self.chat}"}
        return {"bool": False, "timestamptz": _AT, "date": _AT[:10], "bytea": "\\x00",
                "chat_platform": "signal", "timestamp": _AT[:19]}.get(kind)


#: What the rules of such a table let stand in a column.
_RULED: dict[str, dict[str, Any]] = {
    "social_perception": {"origin": "poll", "outcome": "ok", "faces": None},
    "source_health": {"event": "poll"},
    "model_call": {"outcome": "ok"},
    "managed_operation": {"state": "pending"},
    "resource": {"kind": "unit", "state": "active", "waiting_since": None, "waiting_for_id": None},
    "access_statement": {"resource_kind": "group_room", "action": "speak", "effect": "allow"},
    # Written before every row said its unit: only its act tells.
    "nora_act_outcome": {"unit": None, "origin_room": None},
    "audit_log": {
        "kind": "pass.answer", "status": "success", "status_code": None, "error_type": None,
        "cause": "asked", "actor": "nora", "person_id": None, "parent_id": None,
        "taken_up_by_id": None, "trace_id": "a" * 32, "span_id": "b" * 16},
}


def _without_people(said: Any) -> Any:
    if isinstance(said, dict):
        return {name: _without_people(one) for name, one in said.items()
                if not (name in _PEOPLE and one == PERSON)}
    return [_without_people(one) for one in said] if isinstance(said, list) else said


def _named(unit: MadeUnit, table: str, column: str) -> Any:
    if table == "managed_operation" and column in ("snapshot", "detail"):
        return unit.words if column == "detail" else {
            "scope": {"kind": "unit", "id": unit.key}, "nickname": unit.words}
    if table == "bridge_action" and column == "request":
        return {"target": {"kind": "group", "id": unit.chat}, "text": unit.words}
    if table == "bridge_event" and column == "payload":
        return {"handoff": {"unit": unit.key}, "words": unit.words}
    if table == "computer_tasks" and column == "origin":
        return {"platform": "signal", "conversation_id": unit.chat}
    if table == "source_health" and column == "registrations":
        return {unit.key: "id-of-nobody"}
    if table == "revision_blob" and column == "content":
        return (f'[[conversations]]\nplatform = "signal"\nid = "{unit.chat}"\n'
                f'unit = "{unit.key}" # {unit.words}')
    if table == "platform_address" and column in ("native_id", "use"):
        return "room" if column == "use" else unit.chat
    if (table, column) in (("config_revision", "content_sha256"), ("revision_blob", "sha256")):
        return sha(f"settings-{unit.key}")
    if (table, column) == ("config_revision", "file"):
        return "policy.toml"
    if (table, column) == ("access_statement", "resource_key"):
        return room_address("signal", unit.chat).key
    if (table, column) in (("unit_place", "id"), ("place_operation", "subject")):
        return unit.id
    if (table, column) == ("audit_log", "id") or (
            table.startswith("audit_log_") and column == "entry_id"):
        return unit.entry
    if (table, column) == ("resource", "slug"):
        return unit.key
    if column in ("room", "origin_room"):
        return f"signal:{unit.chat}"
    if table in ("culture", "culture_revision") and column in ("key", "culture_key"):
        return f"{unit.key}#unit"
    if column == "operation_id" and not table.startswith("computer"):
        return f"operation-{unit.at}"
    if column == "scope" and table.startswith(("computer", "browser")):
        return computer_unit_scope(unit.key)
    if column == "work":
        return unit.key
    if (table, column) == ("events", "unit_id"):
        return unit.key
    return {
        "unit": unit.key, "unit_key": unit.key, "scope_id": unit.key,
        "scope_kind": "unit", "resource_kind": "unit", "resource_key": unit.key,
        "units": [unit.key], "platform": "signal", "source_platform": "signal",
        "conversation_id": unit.chat, "source_conversation_id": unit.chat, "chat_id": unit.chat,
        "guild_id": unit.guild, "conversation_type": "group",
        "media_json": json.dumps([{"sha256": unit.picture}]), "content_sha256": unit.picture,
        "original_sha256": unit.picture,
    }.get(column)


async def _columns(conn: AsyncConnection) -> dict[str, list[tuple[str, str, str]]]:
    found: dict[str, list[tuple[str, str, str]]] = {}
    for table, column, kind, spelled in await conn.execute(sa.text(
            "SELECT c.relname, a.attname, t.typname, format_type(a.atttypid, a.atttypmod) "
            "FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
            "JOIN pg_type t ON t.oid = a.atttypid WHERE c.relkind = 'r' "
            "AND c.relnamespace = 'public'::regnamespace AND a.attnum > 0 "
            "AND NOT a.attisdropped AND a.attgenerated = '' ORDER BY c.relname, a.attnum")):
        found.setdefault(table, []).append((column, kind, spelled))
    return found


def _numbers(spelled: str) -> str:
    return json.dumps([0.5] * int(spelled.partition("(")[2].rstrip(")")))


async def _insert(
    conn: AsyncConnection, table: str, columns: list[tuple[str, str, str]], row: dict[str, Any],
) -> None:
    given = {name: row[name] for name, _, _ in columns if row.get(name) is not None}
    names = ", ".join(f'"{name}"' for name in given)
    await conn.execute(sa.text(
        f"INSERT INTO {table} ({names}) OVERRIDING SYSTEM VALUE SELECT {names} "
        f"FROM jsonb_populate_record(NULL::{table}, CAST(:row AS jsonb))"),
        {"row": json.dumps(given)})


async def fill(engine: AsyncEngine, units: list[MadeUnit]) -> None:
    """Write the rows. Their words are made up, so the rules of single columns are put away first,
    but for those of a table in `RULED`."""
    async with engine.begin() as conn:
        await conn.execute(sa.text("CREATE SCHEMA put_away"))
        await conn.execute(sa.text(
            "CREATE TABLE put_away.rules AS SELECT conrelid::regclass::text AS of, "
            "conname AS name, pg_get_constraintdef(oid) AS said FROM pg_constraint "
            "WHERE contype = 'c' AND conrelid <> 0 AND connamespace = 'public'::regnamespace "
            "AND conrelid::regclass::text <> ALL(CAST(:ruled AS text[]))"),
            {"ruled": sorted(RULED)})
        for table, name, _ in await _put_away(conn):
            await conn.execute(sa.text(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"'))
        # No trigger may add rows of its own, and a row may stand before the one it points at.
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        columns = await _columns(conn)
        for table, has in columns.items():
            if table in ("alembic_version", "row_history", "unit_erasure"):
                continue
            await conn.execute(sa.text(f"DELETE FROM {table}"))
            each = table in {*ERASED, *LOOSENED, "config_revision"}
            for whose in units if each else [MadeUnit("nobody", 90)]:
                await _insert(conn, table, has, {
                    name: _numbers(spelled) if kind in ("vector", "halfvec")
                    else whose.value(table, name, kind) for name, kind, spelled in has})
        for whose in units:
            await conn.execute(sa.text(
                "INSERT INTO platform_address (platform, native_id, use, space_id) "
                "SELECT 'discord', :guild, 'space', id FROM space WHERE id = :id"),
                {"guild": whose.guild, "id": whose.id})
        for table in HISTORY_TABLES:
            for op, until in (("insert", "now()"), ("update", "NULL")):
                await conn.execute(sa.text(
                    "INSERT INTO row_history (table_name, row_key, op, image, recorded_at, "
                    f"superseded_at) SELECT '{table}', jsonb_build_object('at', t.ctid::text), "
                    f"'{op}', to_jsonb(t), now(), {until} FROM {table} t"))


async def _put_away(conn: AsyncConnection) -> list[Any]:
    return list(await conn.execute(sa.text("SELECT of, name, said FROM put_away.rules")))


async def put_rules_back(engine: AsyncEngine) -> None:
    """From now on every row that is written or changed has to keep the rules of its table."""
    async with engine.begin() as conn:
        for table, name, said in await _put_away(conn):
            await conn.execute(sa.text(
                f'ALTER TABLE {table} ADD CONSTRAINT "{name}" {said.replace(":", chr(92) + ":")} '
                "NOT VALID"))


#: The unit that a test erases, one that begins with its name, and a third.
GOING, NEXT, LAST = MadeUnit("wedding", 11), MadeUnit("wedding-2", 22), MadeUnit("last", 33)


@pytest.fixture(scope="module")
def pg_template(pg_admin, pg_template: str) -> Iterator[str]:
    """The migrated database with those three filled in, so that each test starts from a copy."""
    with _pg_database(pg_admin, pg_template) as url:
        async def filled() -> None:
            engine = create_sql_engine(url)
            await fill(engine, [GOING, NEXT, LAST])
            await engine.dispose()

        asyncio.run(filled())
        yield url.rpartition("/")[2]


def keep_files_in(folder: Path, config: Path) -> None:
    """The example's settings name the folder of whoever runs this; no test writes there."""
    example, theirs = config.read_text("utf-8"), 'data_dir = "~/workspace/nora/data"'
    assert example.count(theirs) == 1
    config.write_text(example.replace(theirs, f'data_dir = "{folder}"'), "utf-8")


async def everything(engine: AsyncEngine) -> dict[str, list[str]]:
    """Every row of every table as text, in one order."""
    async with engine.connect() as conn:
        tables = list(await _columns(conn))
        return {table: sorted(await conn.scalars(sa.text(
            f"SELECT to_jsonb(t)::text FROM {table} t"))) for table in tables}
