"""Work learns of a unit from the policy, from what just happened, or from a stored row it read
without naming a unit. Only the last can bring up one that is off, so every such query is listed
with why it may: `units_that_are_off.json`, by reason."""

import ast
import json
from collections import Counter
from collections.abc import Iterator
from functools import cache
from importlib import import_module
from pathlib import Path

from nora.infra.sql.schema import METADATA

ROOT = Path(__file__).parents[2]
LISTED = Path(__file__).with_name("units_that_are_off.json")
#: Evaluation and migrations never run beside a unit that is off; a command is run by hand.
_ELSEWHERE = ("nora/subject/", "nora/testing/", "nora/infra/sql/migrations/", "_cli.py")
_QUERIES = {"select", "insert", "pg_insert", "update", "delete", "exists"}
_ASKS = {"units_on", "of_units_on", "_units_on", "_is_on", "units_ready"}
_UNIT = {"unit", "unit_key"}
_SCHEMAS = sorted((ROOT / "nora").rglob("*schema*.py"))
for _path in _SCHEMAS:  # Each registers its tables.
    import_module(".".join(_path.relative_to(ROOT).with_suffix("").parts))
_PLACED = {table.name for table in METADATA.tables.values()
           if {"unit", "units", "unit_key"} & set(table.c.keys())}


def _names(node: ast.AST) -> set[str]:
    return {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}


def _functions(body: list[ast.stmt], of: str = "") -> Iterator[tuple[str, ast.AST]]:
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield of + node.name, node
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node.body, f"{node.name}.")


def _columns(body: list[ast.stmt], tables: set[str]) -> set[str]:
    """The names given to one of `tables`, its alias or its columns."""
    found = set(tables)
    for node in body:
        if isinstance(node, ast.Assign) and _names(node.value) & found:
            found |= {name for target in node.targets for name in _names(target)}
    return found


def _names_a_unit(function: ast.AST, columns: set[str]) -> bool:
    """Whether it takes a unit, asks which are on, or compares a row's unit with a value."""
    for node in ast.walk(function):
        if isinstance(node, ast.arg) and node.arg in ("unit", "units"):
            return True
        if isinstance(node, ast.Name | ast.Attribute) and (
                node.id if isinstance(node, ast.Name) else node.attr) in _ASKS:
            return True
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute) \
                and node.left.attr in _UNIT and isinstance(node.ops[0], ast.Eq):
            other = node.comparators[0]
            if not (_names(other) & columns):
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("in_", "contains") and isinstance(
                    node.func.value, ast.Attribute) and node.func.value.attr in _UNIT | {"units"}:
            return True
    return False


@cache
def _tables() -> frozenset[str]:
    """Every name in the code that a table with a unit goes by."""
    named = set()
    for path in _SCHEMAS:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(part, ast.Constant) and part.value in _PLACED
                    for part in ast.walk(node.value)):
                named |= {name for target in node.targets for name in _names(target)
                          if name.isupper()}
    return frozenset(named)


def unnarrowed() -> list[str]:
    """Every query over rows of units that names none."""
    found = []
    for path in sorted((ROOT / "nora").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if any(part in name for part in _ELSEWHERE) or "schema" in path.name:
            continue
        body = ast.parse(path.read_text(encoding="utf-8")).body
        columns = _columns(body, set(_tables()))
        for symbol, function in _functions(body):
            called = {node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
                      for node in ast.walk(function) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute | ast.Name)}
            local = _columns([node for node in ast.walk(function)  # type: ignore[misc]
                              if isinstance(node, ast.Assign)], columns)
            if _names(function) & columns and called & _QUERIES \
                    and not _names_a_unit(function, local):
                found.append(f"{name.removeprefix('nora/')}:{symbol}")
    return found


def test_every_query_that_names_no_unit_says_why_it_may_bring_up_one_that_is_off() -> None:
    listed = json.loads(LISTED.read_text(encoding="utf-8"))
    given = Counter(site for sites in listed.values() for site in sites)
    assert max(given.values()) == 1, "one reason each"
    # A file named by itself is listed whole.
    found = {path if (path := site.partition(":")[0]) in given else site for site in unnarrowed()}
    assert sorted(found - given.keys()) == [], (
        "narrow it with `of_units_on`, or list it under the reason it reaches a unit that is off")
    assert sorted(given.keys() - found) == [], "no longer such a query"
