"""Function changes that show at import time, which the execution record charges to one test."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable, Iterator

_Function = ast.FunctionDef | ast.AsyncFunctionDef
# Python calls these itself while a class body is built, so no call names them.
_CLASS_HOOKS = {"__init_subclass__", "__set_name__"}


def _functions(tree: ast.AST, owners: tuple[str, ...] = ()) -> Iterator[tuple[str, _Function]]:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inside = (*owners, node.name)
            if not isinstance(node, ast.ClassDef):
                yield ".".join(inside), node
            yield from _functions(node, inside)
        else:
            yield from _functions(node, owners)


def _by_name(functions: list[tuple[str, _Function]], *, text: bool) -> dict[str, set[str | None]]:
    found: dict[str, set[str | None]] = defaultdict(set)
    for name, node in functions:
        found[name].add(ast.get_docstring(node) if text else ast.dump(node))
    return found


def _name(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else (
        node.attr if isinstance(node, ast.Attribute) else None)


def _called_at_import(tree: ast.AST) -> set[str | None]:
    """The names a module calls while it loads: decorators, defaults and top-level code."""
    names: set[str | None] = set()
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Call):
            names.add(_name(node.func))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.update(_name(decorator) for decorator in node.decorator_list)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend((*node.decorator_list, *node.args.defaults,
                            *(value for value in node.args.kw_defaults if value)))
        elif not isinstance(node, ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return names


def shows_at_import(old: str, new: str, importers: Iterable[str]) -> bool:
    """Whether a changed function's docstring differs, or it is called while a module loads."""
    before, after = list(_functions(ast.parse(old))), list(_functions(ast.parse(new)))
    was, now = _by_name(before, text=True), _by_name(after, text=True)
    if any(was[name] != now[name] for name in was.keys() & now.keys()):
        return True
    was, now = _by_name(before, text=False), _by_name(after, text=False)
    # A method runs through its class: `REGISTRY = Registry()`.
    changed = {part for name in was.keys() | now.keys() if was.get(name) != now.get(name)
               for part in name.split(".")}
    if not changed:
        return False
    uses = {name: {_name(node) for node in ast.walk(function)} for name, function in after}
    grown = True
    while grown:
        callers = {part for name, used in uses.items() if used & changed
                   for part in name.split(".")}
        grown = bool(callers - changed)
        changed |= callers
    if changed & _CLASS_HOOKS:
        return True
    # ponytail: direct importers only; Complete covers a function passed on before the call.
    return any(_called_at_import(ast.parse(source)) & changed for source in (new, *importers))
