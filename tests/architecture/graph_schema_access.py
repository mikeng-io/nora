"""Require static attribute reads from graph schema modules."""

import ast
from collections import defaultdict
from importlib.util import resolve_name

from tests.architecture.graph_sql_literal_bindings import dotted_name

_LOADERS = {"__import__", "builtins.__import__", "importlib.import_module"}
_SPIKE = "scripts.memory_graph_spike"


def _requires_static_access(name: str) -> bool:
    parent, _, member = name.rpartition(".")
    return name == _SPIKE or (
        parent == "nora.infra.sql" and (member == "schema" or member.endswith("_schema"))
    )


def _qualified(node: ast.AST, aliases: dict[str, set[str]]) -> set[str]:
    name = dotted_name(node)
    if not name:
        return set()
    root, dot, tail = name.partition(".")
    return {prefix + dot + tail for prefix in aliases.get(root, {root})}


def _origin(node: ast.ImportFrom, package: str) -> str:
    name = node.module or ""
    return resolve_name("." * node.level + name, package) if node.level else name


def _aliases(nodes: list[ast.AST], package: str) -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                root = item.name.partition(".")[0]
                aliases[item.asname or root].add(item.name if item.asname else root)
        elif isinstance(node, ast.ImportFrom):
            origin = _origin(node, package)
            for item in node.names:
                aliases[item.asname or item.name].add(f"{origin}.{item.name}")
    assignments = [
        (target.id, node.value)
        for node in nodes if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and node.value is not None
    ]
    while True:
        changed = False
        for name, value in assignments:
            imported = {
                path for path in _qualified(value, aliases)
                if _requires_static_access(path) or path in _LOADERS | {"importlib", "builtins"}
            }
            if imported - aliases.get(name, set()):
                aliases[name].update(imported)
                changed = True
        if not changed:
            return aliases


def _literal_argument(call: ast.Call, index: int, name: str) -> str:
    node = call.args[index] if index < len(call.args) else next(
        (item.value for item in call.keywords if item.arg == name), None,
    )
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _loads_schema(call: ast.Call, aliases: dict[str, set[str]]) -> bool:
    if not (_qualified(call.func, aliases) & _LOADERS):
        return False
    name = _literal_argument(call, 0, "name")
    if name.startswith("."):
        package = _literal_argument(call, 1, "package")
        name = resolve_name(name, package) if package else name
    if _requires_static_access(name):
        return True
    fromlist = call.args[3] if len(call.args) > 3 else next(
        (item.value for item in call.keywords if item.arg == "fromlist"), None,
    )
    return isinstance(fromlist, (ast.List, ast.Tuple)) and any(
        isinstance(item, ast.Constant) and _requires_static_access(f"{name}.{item.value}")
        for item in fromlist.elts
    )


def require_static_schema_access(module: str, parents: dict[ast.AST, ast.AST]) -> None:
    package = module.rpartition(".")[0]
    aliases = _aliases(list(parents), package)
    for node, parent in parents.items():
        if isinstance(node, ast.Call) and _loads_schema(node, aliases):
            raise AssertionError(f"{module}:{node.lineno}: reflective graph schema access")
        if (isinstance(node, ast.ImportFrom) and any(item.name == "*" for item in node.names)
                and _requires_static_access(_origin(node, package))):
            raise AssertionError(f"{module}:{node.lineno}: reflective graph schema access")
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
            continue
        if not any(_requires_static_access(name) for name in _qualified(node, aliases)):
            continue
        if (isinstance(parent, ast.Attribute) and parent.value is node
                and not parent.attr.startswith("__")):
            continue
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and parent.value is node:
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            if all(isinstance(target, ast.Name) for target in targets):
                continue
        raise AssertionError(f"{module}:{node.lineno}: reflective graph schema access")
