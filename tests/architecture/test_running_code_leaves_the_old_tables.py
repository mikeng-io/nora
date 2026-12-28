"""Nothing names a table of the memory from before the graph; the migrations alone still do.

Many of the names are everyday words (`note`, `events`), so those count only where SQL or
`METADATA` names a table; the others count in every string but a docstring. A name put together at
run time and a comma join (`FROM a, note`) are not seen here."""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import Iterator

from nora.infra.sql.schema import METADATA
from tests.architecture.source_scan import ROOT

GONE = frozenset(
    importlib.import_module("nora.infra.sql.migrations.versions.0242_before_the_graph").TABLES)
_MIGRATIONS = "nora/infra/sql/migrations/"

_ANY = "|".join(sorted(GONE, key=len, reverse=True))
_IN_SQL = re.compile(
    r"(?:\b(?:FROM|JOIN|INTO|UPDATE|TABLE|ONLY|TRUNCATE)\s+|to_regclass\('|table_name\s*=\s*')"
    rf'(?:public\.)?"?({_ANY})(?!\w)')
#: In small letters only a whole statement counts, because "what follows from events" is no SQL.
_STATEMENT = re.compile(r"\s*(?:select|with|insert|update|delete|truncate)\s", re.IGNORECASE)
_IN_A_STATEMENT = re.compile(_IN_SQL.pattern, re.IGNORECASE)
_DISTINCT = re.compile(rf"(?<!\w)({'|'.join(sorted(n for n in GONE if '_' in n))})(?!\w)")


def _docstrings(tree: ast.Module) -> set[int]:
    return {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body and isinstance(node.body[0], ast.Expr)
    }


def _keyed(node: ast.Subscript | ast.Call) -> str | None:
    """The table of `METADATA.tables["note"]`, `.tables.get("note")` or `sa.table("note")`."""
    if isinstance(node, ast.Subscript):
        of, key = ast.unparse(node.value), node.slice
    else:
        of = ast.unparse(node.func)
        key = next(iter((*node.args, *(k.value for k in node.keywords if k.arg == "name"))), None)
    reached = re.search(r"(?:^|\.)(?:tables|tables\.get|[Tt]able)$", of)
    value = key.value if reached and isinstance(key, ast.Constant) else None
    return value if isinstance(value, str) and value in GONE else None


def _named(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """Each place that names one of the tables, and which."""
    skipped = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript | ast.Call) and (table := _keyed(node)):
            yield node.lineno, table
            skipped |= {id(part) for part in ast.walk(node)}
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in skipped):
            sql = _IN_A_STATEMENT if _STATEMENT.match(node.value) else _IN_SQL
            for pattern in (sql, _DISTINCT):
                yield from ((node.lineno, found[1].lower())
                            for found in pattern.finditer(node.value))


def test_nothing_names_a_table_from_before_the_graph() -> None:
    named = []
    for part in ("nora", "evals", "scripts"):
        for path in sorted((ROOT / part).rglob("*.py")):
            name = path.relative_to(ROOT).as_posix()
            if not name.startswith(_MIGRATIONS):
                named += [f"{name}:{line} names the table {table}"
                          for line, table in _named(ast.parse(path.read_text(encoding="utf-8")))]
    assert not named, "the memory from before the graph is reached again:\n" + "\n".join(named)
    assert not GONE & set(METADATA.tables)


def test_each_way_to_reach_one_is_seen() -> None:
    for source, table in (
        ('METADATA.tables["events"]', "events"),
        ('METADATA.tables.get("events")', "events"),
        ('sa.Table("note", METADATA)', "note"),
        ('table(name="memo")', "memo"),
        ('sa.text("select body from note")', "note"),
        ("sa.text(\"DELETE FROM row_history WHERE table_name = 'note'\")", "note"),
        ('sa.text("SELECT 1 FROM messages m JOIN note n ON true")', "note"),
        ("sa.text(f'DELETE FROM \"culture\" WHERE {where}')", "culture"),
        ("sa.text(\"SELECT to_regclass('fact')\")", "fact"),
        ('CLEARED = ("messages", "stimulus_pending")', "stimulus_pending"),
    ):
        assert [found for _, found in _named(ast.parse(source))] == [table], source
    for source in ('{"note": "why"}', '"""Reads the note_revision of old."""', "PROFILE = 1",
                   '"what follows from events"'):
        assert not list(_named(ast.parse(source))), source
