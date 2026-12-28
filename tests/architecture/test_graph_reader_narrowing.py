"""Restore reads that leave rows out: the statement of before, with one more condition."""

from __future__ import annotations

import ast
import copy
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols

_SNAPSHOT = "nora.infra.sql.snapshot_at"
_FILTER = "_copied_history"
#: The one condition the filter may add, over the constant the old tables' names stand in.
_LEFT_OUT = "ROW_HISTORY.c.table_name.not_in(BEFORE_THE_GRAPH)"
#: Each narrowed statement and the one it was.
_NARROWED = {
    Site(_SNAPSHOT, "_copy_history", "ee9c01ec8c5ffb001eb3"): "d8f195561825779efe26",
    Site(_SNAPSHOT, "plan", "2f055901d01344c5da5c"): "b8800c87b93a2f9d7df5",
}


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
    ("table_name.not_in(BEFORE_THE_GRAPH)", "table_name.in_(BEFORE_THE_GRAPH)"),
    ("where(*_copied_history(at))", "where(*_copied_history(at)[1:])"),
], ids=["wider-cut", "other-condition", "part-of-the-filter"])
def test_a_filter_that_does_anything_else_is_refused(held, written):
    source = _load(_SNAPSHOT)
    assert held in source
    for new, fingerprint in _NARROWED.items():
        with pytest.raises((AssertionError, ValueError)):
            only_leaves_rows_out(new._replace(fingerprint=fingerprint), new,
                                 lambda _: source.replace(held, written))
