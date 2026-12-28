"""Each table says what of a unit it keeps, so that erasing one can forget none."""

from __future__ import annotations

import re

import pytest
import sqlalchemy as sa

from nora.domain.management import ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.unit_erasure import SqlUnitErasure
from nora.infra.sql.unit_places import Erasing, Stretch
from nora.infra.sql.unit_tables import BY_HASH, ERASED, LOOSENED, NOTHING, STAYS, WHOLE
from nora.policy import bound_in

pytestmark = pytest.mark.asyncio

#: A column called so says whose a row is, or in which room it was written.
_TELLING = {
    "unit", "units", "unit_id", "unit_key", "conversation_id", "chat_id", "origin_room", "room",
    "rooms", "scope_id", "guild_id", "lineage", "space_id", "room_id", "resource_id", "scope",
}
#: Keys that hold nothing back: the entry is emptied of the other one, or goes with it. What an
#: entry was done to is looked at after the entries, for it tells of which unit one is.
_LET_GO = {("audit_log", "audit_log", "n"), ("audit_log_target", "audit_log", "c")}


@pytest.fixture
async def rows(clean_pg_url: str):
    engine = create_sql_engine(clean_pg_url)

    async def read(query: str) -> list[tuple]:
        async with engine.connect() as conn:
            return [tuple(row) for row in await conn.execute(sa.text(query))]

    read.engine = engine  # type: ignore[attr-defined]
    yield read
    await engine.dispose()


async def _columns(rows) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for table, column in await rows(
            "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
            "WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace "
            "AND a.attnum > 0 AND NOT a.attisdropped"):
        found.setdefault(table, set()).add(column)
    return found


async def test_every_table_of_the_schema_is_declared_once(rows) -> None:
    groups = {"erased": set(ERASED), "loosened": set(LOOSENED), "by hash": set(BY_HASH),
              "stays": set(STAYS), "nothing": set(NOTHING)}
    tables = set(await _columns(rows))
    declared = set().union(*groups.values())
    assert not tables - declared, "say in unit_tables what of a unit these keep"
    assert not declared - tables, "declared, but no such table"
    twice = [t for t in tables if sum(t in group for group in groups.values()) > 1]
    assert not twice


async def test_a_table_that_says_whose_its_rows_are_is_erased(rows) -> None:
    columns = await _columns(rows)
    assert not {table for table in NOTHING if columns[table] & _TELLING}
    assert not {table for table, has in columns.items()
                if has & {"unit", "unit_id", "unit_key"} and table not in {*ERASED, *LOOSENED}
                and table not in {"unit_erasure", "row_history"}}


async def test_a_row_that_is_only_loosened_says_of_every_column_what_becomes_of_it(rows) -> None:
    """A column that nobody thought of would go on leading to the unit, or break a rule of the
    table with those that are emptied."""
    columns = await _columns(rows)
    for table, ways in LOOSENED.items():
        for one in ways:
            changed = set(re.findall(r"(?:^|, )(\w+) = ", one.change))
            assert changed | one.keeps == columns[table], table
            assert changed and not changed & one.keeps, table


async def test_what_points_at_a_row_goes_before_it(rows) -> None:
    order = list(ERASED)
    keys = [key[:2] for key in await rows(
        "SELECT conrelid::regclass::text, confrelid::regclass::text, confdeltype::text "
        "FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace")
        if key not in _LET_GO]
    late = {(child, parent) for child, parent in keys
            if parent in ERASED and child in ERASED and child != parent
            and order.index(child) > order.index(parent)}
    assert not late
    # A row that stays may point at none that goes.
    assert not {(child, parent) for child, parent in keys
                if parent in ERASED and child not in ERASED}
    assert {child for child, parent in keys if child == parent and child in ERASED} == WHOLE


async def test_a_row_is_known_through_another_only_while_that_one_is_there() -> None:
    order = list(ERASED)
    for table, held in ERASED.items():
        read = {one.parent for one in held.through} | (
            {"memory_node"} if "memory_node" in held.own else set())
        for parent in read:
            assert order.index(table) < order.index(parent), (table, parent)


async def test_every_word_that_a_condition_asks_for_is_one_the_table_can_hold(rows) -> None:
    """One that no rule of the column allows finds nothing, and nobody is told."""
    rules: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for table, column, kind, said in await rows(
            "SELECT c.conrelid::regclass::text, a.attname, format_type(a.atttypid, NULL), "
            "pg_get_expr(c.conbin, c.conrelid) FROM pg_constraint c JOIN pg_attribute a "
            "ON a.attrelid = c.conrelid AND ARRAY[a.attnum] = c.conkey WHERE c.contype = 'c'"):
        rules.setdefault((table, column), []).append((kind, said))
    asked: dict[tuple[str, str], set[str]] = {}
    for table, held in [*ERASED.items(), *(
            (table, one.where) for table, ways in LOOSENED.items() for one in ways)]:
        for said in (held.own, held.nobody, *(at.only for at in held.at)):
            for column, words in re.findall(
                    r"\bt\.(\w+) (?:=|<>|IN|IS DISTINCT FROM) (\([^()]*\)|'[^']*')", said):
                asked.setdefault((table, column), set()).update(re.findall(r"'([^']*)'", words))
    for table, ways in LOOSENED.items():
        for column, word in re.findall(r"(\w+) = '([^']*)'", " ".join(one.change for one in ways)):
            asked.setdefault((table, column), set()).add(word)
    assert {("access_statement", "resource_kind"), ("managed_membership", "scope_kind"),
            ("managed_operation", "state"), ("resource", "kind")} <= asked.keys() & rules.keys()
    for (table, column), words in asked.items():
        for kind, said in rules.get((table, column), ()):
            for word in words:
                [(allowed,)] = await rows(
                    f"SELECT {said} FROM (SELECT '{word}'::{kind} AS {column}) one")  # noqa: S608
                assert allowed, (table, column, word)
    # Inside an operation a scope is written as the domain calls it.
    assert {"unit", "space", "room"} <= {kind.value for kind in ScopeKind}


async def test_every_condition_finds_rows_and_their_versions(rows) -> None:
    room = ("room", "signal", "h")
    erasing = Erasing(
        "one", ("one",), ("signal:g",), ("g",), ("s",), revisions=("0" * 64,), doubled=("i",),
        stretches=(Stretch(room, 1, 2, True), Stretch(room, 4, 9, False)),
        spelled={room: ("h", "signal:h")})
    erasure = SqlUnitErasure(rows.engine, bound_in)
    assert await erasure.count(erasing) == {} == await erasure.unclear(erasing)
    assert (await erasure.with_echoes(erasing)).echoes == {}


async def test_no_condition_reads_a_column_that_is_not_there(rows) -> None:
    # Of a version a missing column is only empty, so Postgres itself would say nothing.
    columns = await _columns(rows)
    for table in {*ERASED, *LOOSENED} & set(HISTORY_TABLES):
        for held in filter(None, (
                ERASED.get(table), *(one.where for one in LOOSENED.get(table, ())))):
            read = set(re.findall(r"\b[tj]\.(\w+)", " ".join((
                held.own, *(f"{at.where} {at.only} {at.when}" for at in held.at)))))
            read |= {one.column for one in held.through}
            assert read <= columns[table], table
