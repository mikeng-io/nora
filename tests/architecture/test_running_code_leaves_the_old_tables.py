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
#: Where the names stand as words: in the lists of every table there is, kept whole for as long as
#: the tables are, and in the old index's words for its kinds. SQL and table objects count here too.
LISTS = frozenset({
    f"{_SQL}blob_refs.py", f"{_SQL}history.py", f"{_SQL}unit_tables.py",
    "nora/memory/domain/registration.py", "nora/domain/memory_graph.py",
    "nora/domain/memory_index.py", "nora/obs/metric_specs.py",
})
#: What takes the words of a deleted source out of the old index, and what erases a unit out of
#: every table: the tables each reads for it.
DELETES = {"nora/infra/sql/old_index.py": {"memory_node", "memory_edge"},
           "nora/infra/sql/unit_tables.py": {"memory_node", "culture"}}
#: Where the tables are defined and made, and the evals, which run Nora and are no part of it.
_NOT_RUNNING = (f"{_SQL}schema.py", f"{_SQL}migrations/", "nora/subject/", "nora/testing/")

_CONSTANTS = {
    name: table.name for name, table in vars(schema).items()
    if isinstance(table, sa.Table) and table.name in BEFORE_THE_GRAPH
}
_ANY = "|".join(sorted(BEFORE_THE_GRAPH, key=len, reverse=True))
_IN_SQL = re.compile(
    r"(?:\b(?:FROM|JOIN|INTO|UPDATE|TABLE|ONLY|TRUNCATE)\s+|to_regclass\('|table_name\s*=\s*')"
    rf'(?:public\.)?"?({_ANY})(?!\w)')
#: In small letters only a whole statement counts, because "what follows from events" is no SQL.
_STATEMENT = re.compile(r"\s*(?:select|with|insert|update|delete|truncate)\s", re.IGNORECASE)
_IN_A_STATEMENT = re.compile(_IN_SQL.pattern, re.IGNORECASE)
_DISTINCT = re.compile(
    rf"(?<!\w)({'|'.join(sorted(n for n in BEFORE_THE_GRAPH if '_' in n))})(?!\w)")


def _docstrings(tree: ast.Module) -> set[int]:
    return {
        id(node.body[0].value) for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body and isinstance(node.body[0], ast.Expr)
    }


def _of_schema(tree: ast.Module, package: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    """The tables taken from the module that defines them, by import or as its attribute."""
    aliases = {"schema"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {alias.asname for alias in node.names
                        if alias.asname and alias.name == "nora.infra.sql.schema"}
        elif isinstance(node, ast.ImportFrom):
            base = _base(node, package)
            aliases |= {alias.asname or alias.name for alias in node.names
                        if (base, alias.name) == ("nora/infra/sql", "schema")}
            if base == "nora/infra/sql/schema":
                yield from ((node.lineno, _CONSTANTS[alias.name]) for alias in node.names
                            if alias.name in _CONSTANTS)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _CONSTANTS and (
                ast.unparse(node.value).split(".")[-1] in aliases):
            yield node.lineno, _CONSTANTS[node.attr]


def _keyed(node: ast.Subscript | ast.Call) -> str | None:
    """The table of `METADATA.tables["note"]`, `.tables.get("note")` or `sa.table("note")`."""
    if isinstance(node, ast.Subscript):
        of, key = ast.unparse(node.value), node.slice
    else:
        of = ast.unparse(node.func)
        key = next(iter((*node.args, *(k.value for k in node.keywords if k.arg == "name"))), None)
    reached = re.search(r"(?:^|\.)(?:tables|tables\.get|[Tt]able)$", of)
    value = key.value if reached and isinstance(key, ast.Constant) else None
    return value if isinstance(value, str) and value in BEFORE_THE_GRAPH else None


def _named(
    tree: ast.Module, package: tuple[str, ...] = (), *, words: bool = True,
) -> Iterator[tuple[int, str]]:
    """Each place that names one of the tables, and which. `words`: a string that is one counts."""
    yield from _of_schema(tree, package)
    skipped = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript | ast.Call) and (table := _keyed(node)):
            yield node.lineno, table
            skipped |= {id(part) for part in ast.walk(node)}
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in skipped):
            sql = _IN_A_STATEMENT if _STATEMENT.match(node.value) else _IN_SQL
            for pattern in (sql, _DISTINCT) if words else (sql,):
                yield from ((node.lineno, found[1].lower())
                            for found in pattern.finditer(node.value))


def _base(node: ast.ImportFrom, package: tuple[str, ...]) -> str:
    above = package[:len(package) - node.level + 1] if node.level else ()
    return "/".join((*above, *(node.module or "").split("."))).rstrip("/")


def _imported(tree: ast.Module, package: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    """The files the imports of a module name, wherever in it they stand."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name.replace(".", "/") + ".py") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _base(node, package)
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
        package = tuple(name.split("/")[:-1])
        reached += [f"{name}:{line} names the table {table}"
                    for line, table in _named(tree, package, words=name not in LISTS)
                    if table not in DELETES.get(name, ())]
        reached += [f"{name}:{line} imports {module}" for line, module in _imported(tree, package)
                    if module in GOES_WITH_THEM]
    assert not reached, "the memory before the graph is reached again:\n" + "\n".join(reached)


_HERE = ("nora", "infra", "sql")


def test_each_way_to_reach_one_is_seen() -> None:
    assert set(_CONSTANTS.values()) == BEFORE_THE_GRAPH
    for source, table in (
        ("from nora.infra.sql.schema import MESSAGES, NOTE", "note"),
        ("from nora.infra.sql import schema as s\nsa.select(s.REMINDERS)", "reminders"),
        ("from .schema import NOTE", "note"),
        ("from . import schema\nschema.NOTE", "note"),
        ("import nora.infra.sql.schema\nnora.infra.sql.schema.NOTE", "note"),
        ('METADATA.tables["events"]', "events"),
        ('METADATA.tables.get("events")', "events"),
        ('table(name="memo")', "memo"),
        ('sa.text("select body from note")', "note"),
        ("sa.text(\"DELETE FROM row_history WHERE table_name = 'note'\")", "note"),
        ('sa.table("memo", sa.column("id"))', "memo"),
        ('sa.text("SELECT 1 FROM messages m JOIN note n ON true")', "note"),
        ("sa.text(f'DELETE FROM \"culture\" WHERE {where}')", "culture"),
        ("sa.text(\"SELECT to_regclass('fact')\")", "fact"),
        ('CLEARED = ("messages", "stimulus_pending")', "stimulus_pending"),
    ):
        assert [found for _, found in _named(ast.parse(source), _HERE)] == [table], source
    for source in ('{"note": "why"}', '"""Reads the note_revision of old."""', "PROFILE = 1",
                   '"what follows from events"'):
        assert not list(_named(ast.parse(source))), source


def test_an_import_is_seen_wherever_it_stands() -> None:
    for source in (
        "from nora.infra.sql import engine, notes",
        "import nora.infra.sql.notes",
        "def late():\n    from nora.infra.sql.notes import SqlNoteStore",
        "from . import notes", "from .notes import SqlNoteStore", "from ..sql import notes",
    ):
        found = {module for _, module in _imported(ast.parse(source), _HERE)}
        assert "nora/infra/sql/notes.py" in found, source


def test_the_lists_name_files_that_are_there_and_only_shrink() -> None:
    named = GOES_WITH_THEM | LISTS | set(DELETES)
    gone = sorted(name for name in named if not (ROOT / name).is_file())
    assert not gone, f"{gone} went; take them out of the list"
    assert (len(GOES_WITH_THEM), len(LISTS), len(DELETES), len(_NOT_RUNNING)) == (23, 7, 2, 4)
