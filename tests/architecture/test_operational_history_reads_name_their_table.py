"""A read of `row_history` outside the query engine keeps to one operational table.

`row_history` holds the versions of graph rows beside those of every other table. A reader the
graph census lets through as operational names its table in the query, and touches the history
in no other place, so no version of a graph row can be in its answer."""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from nora.domain.access_contract import Action
from nora.infra.sql import statement_changes
from nora.infra.sql.statement_reads import Place, SubjectsWhere
from nora.memory.domain.registration import NON_GRAPH_TABLES
from tests.architecture.graph_reader_sql_owners import OPERATIONAL_HISTORY_OWNERS

#: Each module that reads the history as operational, and the one function that touches the table.
TOUCHES = {"nora.infra.sql.statement_changes": "_held"}
#: What `changes` reads of a version of a statement. The operation that gave it is not among it.
IMAGE_KEYS = {"subject_id", "resource_kind", "resource_key", "action", "effect", "source",
              "created_at"}


def test_one_function_of_each_operational_reader_touches_the_history() -> None:
    assert {module for module, _ in OPERATIONAL_HISTORY_OWNERS} == TOUCHES.keys()
    assert {NON_GRAPH_TABLES[table] for table in OPERATIONAL_HISTORY_OWNERS.values()} == {
        "operational"}
    for module, only in TOUCHES.items():
        source = Path(str(importlib.import_module(module).__file__)).read_text()
        touching = [
            getattr(node, "name", None) or ast.unparse(node)
            for node in ast.parse(source).body
            if {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & {"_H", "ROW_HISTORY"}
        ]
        assert touching == ["_H = ROW_HISTORY", only], module


class _Asked:
    """An engine that keeps the query it is given and finds nothing."""

    def __init__(self) -> None:
        self.queries: list[sa.Select[Any]] = []

    def connect(self) -> _Asked:
        return self

    async def __aenter__(self) -> _Asked:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def execute(self, query: sa.Select[Any]) -> _Asked:
        self.queries.append(query)
        return self

    def all(self) -> list[Any]:
        return []


@pytest.mark.parametrize("person", [None, "", "dora"])
async def test_every_read_of_the_history_names_its_table_and_only_these_keys(
    person: str | None,
) -> None:
    asked = SubjectsWhere(places=(Place("unit", "a", (Action.VIEW.value,)),), person=person)
    engine: Any = _Asked()
    await statement_changes.changes_of(engine, asked, before=None, skip=0, limit=1)
    (query,) = engine.queries
    sql = " ".join(str(query.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).split())
    assert len(re.findall(r"(?:FROM|JOIN|,) row_history\b(?!\.)", sql)) == 1
    assert sql.count("row_history.table_name = 'access_statement'") == 1
    assert set(re.findall(r"row_history\.image ->> '(\w+)'", sql)) == IMAGE_KEYS
    assert sql.count("row_history.image") == len(re.findall(r"row_history\.image ->> '\w+'", sql))
    # The filter binds the whole read: it is one of the conditions that must all hold.
    conditions = statement_changes._held(asked).element.whereclause
    assert conditions.operator is sa.sql.operators.and_
    assert "row_history.table_name = 'access_statement'" in {
        str(c.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for c in conditions.clauses}
