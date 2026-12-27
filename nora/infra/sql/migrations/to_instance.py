"""Move what stands on a workspace to the instance, or back (`0225_instance`).

Only policy.toml says how many workspaces there were, and most processes that migrate never read
it. They leave the rows and the new checks unvalidated, which is the mark that the move waits; the
next one that has read the file finishes it (`run_migrations(workspaces=...)`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

#: `resource_registry.INSTANCE`, as the rows spell it.
INSTANCE = ("instance", "instance")
WORKSPACE = "workspace"
#: Table, its two columns that name a place, and which of its rows still say something.
PLACED = (
    ("access_statement", "resource_kind", "resource_key", "true"),
    ("managed_scoped_name", "scope_kind", "scope_id", "true"),
    ("managed_membership", "scope_kind", "scope_id", "state = 'member'"),
    ("managed_membership_support", "scope_kind", "scope_id", "false"),
    ("managed_observation", "scope_kind", "scope_id", "false"),
)
CHECKS = {
    "access_statement": (
        "ck_access_statement_action", "ck_access_statement_resource_kind",
        "ck_access_statement_direct_resource", "ck_access_statement_instance_action"),
    **{table: (f"ck_{table}_scope_kind",)
       for table in ("managed_membership", "managed_observation", "managed_scoped_name")},
}
#: Where a journaled change names a scope.
_SCOPES = ("target_scope", "scope", "profile_scope")
_NAMED = ", ".join(f"(snapshot->'{name}')" for name in _SCOPES)
_OPEN = f"""
    FROM managed_operation, LATERAL (VALUES {_NAMED}) AS named(place)
    WHERE state <> 'complete' AND place->>'kind' = :kind
"""


class StandsOnWorkspaceError(RuntimeError):
    """What stands on a workspace cannot move to the instance without widening it."""


def _run(bind: Connection, sql: str, **values: object) -> sa.CursorResult[*tuple[Any, ...]]:
    return bind.execute(sa.text(sql), values)


def waits(bind: Connection) -> bool:
    """Whether a process that had not read policy.toml left the move to one that has."""
    return bool(_run(
        bind, "SELECT EXISTS (SELECT FROM pg_constraint WHERE NOT convalidated "
        "AND conrelid = to_regclass('access_statement') AND conname = :name)",
        name="ck_access_statement_resource_kind").scalar_one())


def settled(bind: Connection) -> None:
    """Hold every row to the new checks from now on."""
    for table, names in CHECKS.items():
        for name in names:
            _run(bind, f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")


def named_anywhere(bind: Connection, kind: str) -> bool:
    """Whether a row, a journaled change or the history of one names a place of this kind."""
    rows = [f"SELECT FROM {table} WHERE {of_kind} = :kind" for table, of_kind, _, _ in PLACED]
    rows += [f"SELECT FROM row_history WHERE table_name = '{table}' AND row_key->>'{of_kind}' = :kind"  # noqa: E501
             for table, of_kind, _, _ in PLACED]
    rows += [f"SELECT FROM managed_operation WHERE snapshot->'{name}'->>'kind' = :kind"
             for name in _SCOPES]
    asked = " OR ".join(f"EXISTS ({row})" for row in rows)
    return bool(_run(bind, f"SELECT {asked}", kind=kind).scalar_one())


def standing(bind: Connection, kind: str) -> list[tuple[str, str, int]]:
    """The places of this kind on which something still stands: table, key, how many."""
    found = [
        (table, str(row[0]), int(row[1]))
        for table, of_kind, of_key, said in PLACED
        for row in _run(
            bind, f"SELECT {of_key}, count(*) FROM {table} WHERE {of_kind} = :kind AND {said} "  # noqa: S608
            "GROUP BY 1 ORDER BY 1", kind=kind)]
    return found + [
        ("managed_operation", str(row[0]), int(row[1])) for row in _run(
            bind, "SELECT place->>'id', count(DISTINCT operation_id)" + _OPEN
            + "GROUP BY 1 ORDER BY 1", kind=kind)]


def told(found: Iterable[tuple[str, str, int]]) -> str:
    return ", ".join(f"{count} in {table} on {key!r}" for table, key, count in found)


@contextmanager
def _unrecorded(bind: Connection) -> Iterator[None]:
    """The row stays where it was and only its place has another name: no change for history."""
    before = _run(bind, "SELECT current_setting('nora.row_history', true)").scalar()
    _run(bind, "SET LOCAL nora.row_history = 'off'")
    yield
    _run(bind, "SELECT set_config('nora.row_history', :before, true)", before=before or "")


def rename(bind: Connection, place: tuple[str, str], to: tuple[str, str]) -> None:
    """Give a place its other name in every row, in the journal and in the history of both."""
    named = dict(zip(("kind", "key", "to_kind", "to_key"), (*place, *to), strict=True))
    with _unrecorded(bind):
        for table, of_kind, of_key, _ in PLACED:
            _run(bind, f"UPDATE {table} SET {of_kind} = :to_kind, {of_key} = :to_key "  # noqa: S608
                 f"WHERE {of_kind} = :kind AND {of_key} = :key", **named)
            new = (f"jsonb_build_object('{of_kind}', CAST(:to_kind AS text), "
                   f"'{of_key}', CAST(:to_key AS text))")
            _run(bind, "UPDATE row_history "  # noqa: S608
                 f"SET row_key = row_key || {new}, image = image || {new} "
                 f"WHERE table_name = '{table}' AND row_key->>'{of_kind}' = :kind "
                 f"AND row_key->>'{of_key}' = :key", **named)
        new = "jsonb_build_object('kind', CAST(:to_kind AS text), 'id', CAST(:to_key AS text))"
        for name in _SCOPES:
            for table, column, path, only in (
                ("managed_operation", "snapshot", name, "true"),
                ("row_history", "image", f"snapshot,{name}", "table_name = 'managed_operation'"),
            ):
                at = f"{column} #> '{{{path}}}'"
                _run(bind, f"UPDATE {table} "  # noqa: S608
                     f"SET {column} = jsonb_set({column}, '{{{path}}}', {new}) "
                     f"WHERE {only} AND {at}->>'kind' = :kind AND {at}->>'id' = :key", **named)


def copy(bind: Connection, place: tuple[str, str], to: tuple[str, str]) -> None:
    """Let all that stands on a place, with its history, stand on another one too."""
    named = dict(zip(("kind", "key", "to_kind", "to_key"), (*place, *to), strict=True))
    with _unrecorded(bind):
        for table, of_kind, of_key, _ in PLACED:
            columns = [column["name"] for column in sa.inspect(bind).get_columns(table)]
            rest = ", ".join(name for name in columns if name not in (of_kind, of_key))
            _run(bind, f"INSERT INTO {table} ({of_kind}, {of_key}, {rest}) "  # noqa: S608
                 f"SELECT :to_kind, :to_key, {rest} FROM {table} "
                 f"WHERE {of_kind} = :kind AND {of_key} = :key", **named)
            new = (f"jsonb_build_object('{of_kind}', CAST(:to_kind AS text), "
                   f"'{of_key}', CAST(:to_key AS text))")
            _run(bind, f"""
                WITH version AS MATERIALIZED (
                    SELECT h.*, nextval(pg_get_serial_sequence('row_history', 'id')) AS new_id
                    FROM row_history h WHERE table_name = '{table}'
                      AND row_key->>'{of_kind}' = :kind AND row_key->>'{of_key}' = :key)
                INSERT INTO row_history
                    (id, table_name, row_key, op, image, recorded_at, superseded_at, superseded_by)
                OVERRIDING SYSTEM VALUE
                SELECT v.new_id, v.table_name, v.row_key || {new}, v.op, v.image || {new},
                       v.recorded_at, v.superseded_at, later.new_id
                FROM version v LEFT JOIN version later ON later.id = v.superseded_by
            """, **named)  # noqa: S608 — table and column names are the constants above


def settle(bind: Connection, declared: Collection[str]) -> None:
    """Move the only workspace of policy.toml to the instance. What stands on one of several stops
    it; what stands on one the file does not name applied to nothing, and goes."""
    found = standing(bind, WORKSPACE)
    if found and "" in declared:
        raise StandsOnWorkspaceError(
            f"something stands on a workspace ({told(found)}), and a unit in policy.toml no longer "
            "says which workspace it was in. Nothing was moved. Write the `workspace` keys back as "
            "they were, then start again")
    one = next(iter(declared)) if len(declared) == 1 else ""
    if kept := [row for row in found if row[1] in declared and row[1] != one]:
        raise StandsOnWorkspaceError(
            f"something stands on one of several workspaces ({told(kept)}). There are none any "
            "more, and moving it to the instance would widen it to every unit. Nothing was moved. "
            "Give it on the units it is meant for (docs/operations/backup-and-upgrade.md, "
            "«Upgrades»), then start again")
    for table, of_kind, key, _ in PLACED:
        _run(bind, f"DELETE FROM {table} WHERE {of_kind} = :kind AND {key} <> :one",  # noqa: S608
             kind=WORKSPACE, one=one)
    # An open change that can never apply would hold every later one back.
    never = f"SELECT operation_id {_OPEN} AND place->>'id' <> :one"
    _run(bind, "UPDATE managed_operation SET state = 'complete', outcome = 'denied', "  # noqa: S608
         f"detail = 'unknown-scope', updated_at = now() WHERE operation_id IN ({never})",
         kind=WORKSPACE, one=one)
    if one:
        rename(bind, (WORKSPACE, one), INSTANCE)
    settled(bind)
