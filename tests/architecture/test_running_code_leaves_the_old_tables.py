"""Nothing that runs reads or writes a table of the memory before the graph.

A table is reached by its object in `nora.infra.sql.schema`, by its name in SQL or in `METADATA`,
or through a module that does. Many of the names are everyday words (`note`, `events`), so those
count only where SQL or `METADATA` names a table; the others count in every string but a docstring.
A name put together at run time is not seen here."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

import sqlalchemy as sa

from nora.infra.sql import schema
from nora.memory import BEFORE_THE_GRAPH
from tests.architecture.source_scan import ROOT

_SQL = "nora/infra/sql/"
_MEMORY = "nora/memory/adapters/"
#: What works on those tables and goes with them. Nothing that runs imports one of these.
GOES_WITH_THEM = frozenset({
    *(f"{_SQL}{name}.py" for name in (
        "graph_entry_about", "graph_projection", "graph_read", "lessons", "memory_graph",
        "memory_index", "notes", "profile", "reminders", "snapshot", "standing", "stimuli")),
    *(f"{_MEMORY}{name}.py" for name in (
        "cutover", "cutover_check", "cutover_import", "cutover_import_io", "cutover_schema",
        "cutover_settle", "cutover_vectors")),
    *(f"nora/memory/domain/cutover_{name}.py" for name in ("columns", "plan", "rules", "settle")),
})
#: Lists of every table there is, kept whole for as long as the tables are, and the old index's
#: own words for its kinds. None of them reads or writes a table.
LISTS = frozenset({
    f"{_SQL}blob_refs.py", f"{_SQL}history.py", f"{_SQL}schema.py",
    "nora/memory/domain/registration.py", "nora/domain/memory_graph.py",
    "nora/domain/memory_index.py", "nora/obs/metric_specs.py",
})
#: What takes the words of a deleted source out of the old index, until the tables go.
DELETES = "nora/infra/sql/old_index.py"
#: Evals run Nora and are no part of it.
_NOT_RUNNING = ("nora/infra/sql/migrations/", "nora/subject/", "nora/testing/")

_CONSTANTS = {
    name: table.name for name, table in vars(schema).items()
    if isinstance(table, sa.Table) and table.name in BEFORE_THE_GRAPH
}
_ANY = "|".join(sorted(BEFORE_THE_GRAPH, key=len, reverse=True))
_IN_SQL = re.compile(
    r"(?:\b(?:FROM|JOIN|INTO|UPDATE|TABLE|ONLY|TRUNCATE)\s+|to_regclass\(')"
    rf'(?:public\.)?"?({_ANY})(?!\w)')
_DISTINCT = re.compile(
    rf"(?<!\w)({'|'.join(sorted(n for n in BEFORE_THE_GRAPH if '_' in n))})(?!\w)")


def _docstrings(tree: ast.Module) -> set[int]:
    return {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body and isinstance(node.body[0], ast.Expr)
    }


def _named(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """Each place that names one of the tables, and which."""
    skipped = _docstrings(tree)
    aliases = {
        alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        and node.module == "nora.infra.sql" for alias in node.names if alias.name == "schema"
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "nora.infra.sql.schema":
            yield from ((node.lineno, _CONSTANTS[alias.name]) for alias in node.names
                        if alias.name in _CONSTANTS)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in aliases and node.attr in _CONSTANTS:
                yield node.lineno, _CONSTANTS[node.attr]
        elif isinstance(node, ast.Subscript | ast.Call):
            of = node.value if isinstance(node, ast.Subscript) else node.func
            key = node.slice if isinstance(node, ast.Subscript) else next(iter(node.args), None)
            wanted = "tables" if isinstance(node, ast.Subscript) else "table"
            if (isinstance(of, ast.Attribute) and of.attr == wanted
                    and isinstance(key, ast.Constant) and key.value in BEFORE_THE_GRAPH):
                yield node.lineno, str(key.value)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in skipped):
            for pattern in (_IN_SQL, _DISTINCT):
                yield from ((node.lineno, found[1]) for found in pattern.finditer(node.value))


def _imported(tree: ast.Module, package: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    """The files the imports of a module name, wherever in it they stand."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name.replace(".", "/") + ".py") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            above = package[:len(package) - node.level + 1] if node.level else ()
            base = "/".join((*above, *(node.module or "").split("."))).rstrip("/")
            yield node.lineno, f"{base}.py"
            yield from ((node.lineno, f"{base}/{alias.name}.py") for alias in node.names)


def _running() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted((ROOT / "nora").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name not in GOES_WITH_THEM and not name.startswith(_NOT_RUNNING):
            yield name, ast.parse(path.read_text(encoding="utf-8"))


def test_nothing_that_runs_reaches_a_table_from_before_the_graph() -> None:
    reached = []
    for name, tree in _running():
        if name not in LISTS and name != DELETES:
            reached += [f"{name}:{line} names the table {table}" for line, table in _named(tree)]
        reached += [f"{name}:{line} imports {module}"
                    for line, module in _imported(tree, tuple(name.split("/")[:-1]))
                    if module in GOES_WITH_THEM]
    assert not reached, "the memory before the graph is reached again:\n" + "\n".join(reached)


def test_each_way_to_reach_one_is_seen() -> None:
    assert set(_CONSTANTS.values()) == BEFORE_THE_GRAPH
    for source, table in (
        ("from nora.infra.sql.schema import MESSAGES, NOTE", "note"),
        ("from nora.infra.sql import schema as s\nsa.select(s.REMINDERS)", "reminders"),
        ('METADATA.tables["events"]', "events"),
        ('sa.table("memo", sa.column("id"))', "memo"),
        ('sa.text("SELECT 1 FROM messages m JOIN note n ON true")', "note"),
        ("sa.text(f'DELETE FROM \"culture\" WHERE {where}')", "culture"),
        ("sa.text(\"SELECT to_regclass('fact')\")", "fact"),
        ('CLEARED = ("messages", "stimulus_pending")', "stimulus_pending"),
    ):
        assert [found for _, found in _named(ast.parse(source))] == [table], source
    for source in ('{"note": "why"}', '"""Reads the note_revision of old."""', "PROFILE = 1",
                   '"what follows from events"'):
        assert not list(_named(ast.parse(source))), source


def test_an_import_is_seen_wherever_it_stands() -> None:
    package = ("nora", "infra", "sql")
    for source in (
        "from nora.infra.sql import engine, notes",
        "import nora.infra.sql.notes",
        "def late():\n    from nora.infra.sql.notes import SqlNoteStore",
        "from . import notes", "from .notes import SqlNoteStore", "from ..sql import notes",
    ):
        found = {module for _, module in _imported(ast.parse(source), package)}
        assert "nora/infra/sql/notes.py" in found, source


def test_the_two_lists_name_files_that_are_there() -> None:
    named = GOES_WITH_THEM | LISTS | {DELETES}
    gone = sorted(name for name in named if not (ROOT / name).is_file())
    assert not gone, f"{gone} went; take them out of the list"
