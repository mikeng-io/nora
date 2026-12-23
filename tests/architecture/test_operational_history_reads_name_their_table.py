"""A read of `row_history` outside the query engine keeps to one operational table.

`row_history` holds the versions of graph rows beside those of every other table. A reader the
graph census lets through as operational names its table in the query, and touches the history
in no other place, so no version of a graph row can be in its answer."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

from sqlalchemy.dialects import postgresql

from nora.domain.access_contract import Action
from nora.infra.sql import statement_changes
from nora.infra.sql.statement_reads import Place, SubjectsWhere
from nora.memory.domain.registration import NON_GRAPH_TABLES
from tests.architecture.graph_reader_sql_owners import OPERATIONAL_HISTORY_OWNERS


def test_each_operational_history_owner_reads_one_operational_table_alone() -> None:
    by_module: dict[str, set[str]] = {}
    for (module, symbol), table in OPERATIONAL_HISTORY_OWNERS.items():
        assert NON_GRAPH_TABLES[table] == "operational"
        by_module.setdefault(module, set()).add(symbol)
    for module, symbols in by_module.items():
        source = Path(str(importlib.import_module(module).__file__)).read_text()
        for node in ast.parse(source).body:
            named = getattr(node, "name", None)
            history = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & {
                "_H", "ROW_HISTORY"}
            binds_the_alias = isinstance(node, ast.Assign)
            assert not history or named in symbols or binds_the_alias, (module, named)


def test_the_history_of_statements_is_read_by_its_table_name() -> None:
    asked = SubjectsWhere(places=(Place("unit", "a", (Action.VIEW.value,)),))
    held = statement_changes._held(asked).element
    sql = str(held.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert sql.count("FROM row_history") == 1
    where = sql.partition("WHERE")[2]
    assert "row_history.table_name = 'access_statement' AND" in " ".join(where.split())
