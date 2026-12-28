"""Reads the statements written with SQLAlchemy in a source file."""

from __future__ import annotations

import ast
from pathlib import Path

from nora.infra.sql import schema

ROOT = Path(__file__).resolve().parents[2]


def table_of(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """A schema table named by a constant, `schema.CONSTANT`, or a local alias."""
    if isinstance(node, ast.Name):
        if node.id in aliases:
            return aliases[node.id]
        return getattr(getattr(schema, node.id, None), "name", None)
    if isinstance(node, ast.Attribute):
        return getattr(getattr(schema, node.attr, None), "name", None)
    return None


def table_aliases(scope: ast.AST, inherited: dict[str, str]) -> dict[str, str]:
    """Simple `name = <table>` assignments in `scope` (not nested defs)."""
    out = dict(inherited)
    for node in own_nodes(scope):
        if (
            isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            table = table_of(node.value, out)
            if table is not None:
                out[node.targets[0].id] = table
    return out


def own_nodes(scope: ast.AST) -> list[ast.AST]:
    """Every node in `scope`, not descending into a nested def."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        out.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(ast.iter_child_nodes(node))
    return out


def callee(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None
