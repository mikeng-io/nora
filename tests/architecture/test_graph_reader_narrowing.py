"""Reads that give less than before: rows left out, or tables that are gone."""

from __future__ import annotations

import ast
import copy
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols
from tests.architecture.test_graph_reader_structural_proofs import reader_classification

_SNAPSHOT = "nora.infra.sql.snapshot_at"
_FILTER = "_copied_history"
#: The one condition the filter may add: a table that is gone has nothing to fill.
_LEFT_OUT = "ROW_HISTORY.c.table_name.in_(copied_tables())"
#: Each narrowed statement and the one it was.
_NARROWED = {
    Site(_SNAPSHOT, "_copy_history", "ee9c01ec8c5ffb001eb3"): "d8f195561825779efe26",
    Site(_SNAPSHOT, "plan", "2f055901d01344c5da5c"): "b8800c87b93a2f9d7df5",
}
_EFFECTS = "nora.subject.effects"
_HIDE = "nora.subject.window_hide"
_ANY_TABLE = "__dynamic_graph_table__"
#: Each read that names what it reads now that the old tables are gone, the one it was, and
#: every table it may still read.
_FEWER_TABLES = {
    Site(_EFFECTS, "read_effects.read", "45cbd751ba37923ff04e"):
        ("7dfe53f02b4e229099a2", frozenset({"bridge_action", "messages"})),
    Site(_EFFECTS, "read_effects.read", "b290dab84b37fe1d44ce"):
        ("5140a0b440742c46ee5a", frozenset({"row_history"})),
    Site(_HIDE, "<module>", "9ce45a6a6303f5dc5139"):
        ("ebdddd873261d54b63a8", frozenset({"messages"})),
    Site(_HIDE, "_find_recorded_deliveries", "c85c8f2fe166544c86c9"):
        ("35127f6a049456c05aac", frozenset({"messages"})),
}


def reads_fewer_tables(
    old: Site, new: Site, tables: tuple[frozenset[str], frozenset[str]], pins: tuple[dict, dict],
) -> bool:
    """Whether `new` is a named read that lost tables and kept its class and its count."""
    fingerprint, left = _FEWER_TABLES.get(new, (None, frozenset()))
    if fingerprint != old.fingerprint or old[:2] != new[:2]:
        return False
    before, after = tables
    assert after == left and (_ANY_TABLE in before or after < before), (old, new, tables)
    was, now = pins
    assert reader_classification(was) == reader_classification(now), (old, new)
    assert was["count"] == now["count"], (old, new)
    return True


def _kept_condition(tree: ast.Module) -> ast.expr:
    """The condition the filter keeps from before; what it adds may only leave rows out."""
    owner, = (node for node, symbol in _symbols(tree) if symbol == _FILTER)
    assert isinstance(owner, ast.FunctionDef) and not owner.decorator_list
    assert [arg.arg for arg in owner.args.args] == ["at"]
    prose, answer = owner.body
    assert isinstance(prose, ast.Expr) and isinstance(prose.value, ast.Constant)
    assert isinstance(answer, ast.Return) and isinstance(answer.value, ast.Tuple)
    kept, left_out = answer.value.elts
    assert ast.unparse(left_out) == _LEFT_OUT
    return kept


def only_leaves_rows_out(old: Site, new: Site, load: Callable[[str], str | None]) -> bool:
    """Whether `new` is `old` again once the filter's added condition is taken away."""
    if _NARROWED.get(new) != old.fingerprint or old[:2] != new[:2]:
        return False
    tree = ast.parse(load(new.module) or "")
    kept = _kept_condition(tree)
    owner, = (node for node, symbol in _symbols(tree) if symbol == new.symbol)
    call, = (node for node in _scoped_nodes(owner)
             if isinstance(node, ast.Call) and _fingerprint(node) == new.fingerprint)
    before = copy.deepcopy(call)
    filtered, = (node for node in ast.walk(before) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == "where")
    assert [ast.unparse(arg) for arg in filtered.args] == [f"*{_FILTER}(at)"]
    filtered.args = [kept]
    assert _fingerprint(before) == old.fingerprint, (old, new)
    return True


def _load(module: str) -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / (module.replace(".", "/") + ".py")).read_text()


@pytest.mark.parametrize("new", _NARROWED, ids=lambda site: site.symbol)
def test_a_restore_read_is_the_one_of_before_with_rows_left_out(new):
    old = new._replace(fingerprint=_NARROWED[new])
    assert only_leaves_rows_out(old, new, _load)
    assert not only_leaves_rows_out(new._replace(fingerprint="0" * 20), new, _load)
    assert not only_leaves_rows_out(old, new._replace(fingerprint="0" * 20), _load)


@pytest.mark.parametrize(("held", "written"), [
    ("ROW_HISTORY.c.recorded_at <= at", "ROW_HISTORY.c.id > 0"),
    ("table_name.in_(copied_tables())", "table_name.in_(HISTORY_TABLES)"),
    ("where(*_copied_history(at))", "where(*_copied_history(at)[1:])"),
], ids=["wider-cut", "other-condition", "part-of-the-filter"])
def test_a_filter_that_does_anything_else_is_refused(held, written):
    source = _load(_SNAPSHOT)
    assert held in source
    for new, fingerprint in _NARROWED.items():
        with pytest.raises((AssertionError, ValueError)):
            only_leaves_rows_out(new._replace(fingerprint=fingerprint), new,
                                 lambda _: source.replace(held, written))


_PIN = {"count": 1, "guard": "guarded"}


@pytest.mark.parametrize("new", _FEWER_TABLES, ids=lambda site: site.fingerprint)
def test_a_read_that_lost_tables_keeps_its_class_and_gains_nothing(new):
    fingerprint, left = _FEWER_TABLES[new]
    old = new._replace(fingerprint=fingerprint)
    wide = frozenset({_ANY_TABLE})
    assert reads_fewer_tables(old, new, (wide, left), (_PIN, _PIN))
    other = new._replace(fingerprint="0" * 20)
    assert not reads_fewer_tables(old, other, (wide, left), (_PIN, _PIN))
    for tables, pins in (
        ((wide, left | {"claim"}), (_PIN, _PIN)),
        ((left, left), (_PIN, _PIN)),
        ((wide, left), (_PIN, {**_PIN, "guard": "unguarded"})),
        ((wide, left), (_PIN, {**_PIN, "count": 2})),
    ):
        with pytest.raises(AssertionError):
            reads_fewer_tables(old, new, tables, pins)
