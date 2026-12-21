"""Find callable docstrings exposed by Nora's native tool registrations."""

from __future__ import annotations

import ast
import os
from collections import defaultdict
from collections.abc import Iterator
from functools import cached_property
from importlib.util import resolve_name
from pathlib import Path

from scripts.git_changes import BlobReader, git

Function = ast.FunctionDef | ast.AsyncFunctionDef
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_CATALOG = "nora/agent/catalog/entries/__init__.py"


def _string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _in_scope(node: ast.AST):
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, (*_FUNCTION, ast.ClassDef)):
            yield from _in_scope(child)


def _declares_tool(tree: ast.Module, registration: ast.Call, name: str) -> bool:
    declared = next((kw.value for kw in registration.keywords if kw.arg == "declared"), None)
    if not (
        isinstance(declared, ast.Subscript) and isinstance(declared.value, ast.Name)
        and _string(declared.slice) == name
    ):
        return False
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Dict)
            and any(isinstance(target, ast.Name) and target.id == declared.value.id
                    for target in statement.targets)
        ):
            return any(
                _string(key) == name and isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name) and value.func.id == "NativeTool"
                for key, value in zip(statement.value.keys, statement.value.values, strict=True)
            )
    return False


def _named(tree: ast.Module, node: ast.AST | None) -> str | None:
    """A tool name spelled inline or as a module constant."""
    if isinstance(node, ast.Name):
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == node.id for t in statement.targets
            ):
                return _string(statement.value)
    return _string(node)


class ToolDocstrings:
    def __init__(self, root: Path, revision: str | None, blobs: BlobReader):
        self.root = root
        self.revision = revision
        self.blobs = blobs
        self.trees: dict[str, ast.Module] = {}

    def _paths(self, pattern: str, path: str) -> list[str]:
        revision = (self.revision,) if self.revision else ("--cached",)
        matches = git(
            self.root, "grep", "-l", "-z", "-F", "-e", pattern, *revision, "--", path, no_match=True
        )
        prefix = f"{self.revision}:" if self.revision else ""
        return [os.fsdecode(field).removeprefix(prefix) for field in matches.split(b"\0") if field]

    def _tree(self, path: str) -> ast.Module:
        if path not in self.trees:
            self.trees[path] = ast.parse(self.blobs.read(self.revision, path), filename=path)
        return self.trees[path]

    @cached_property
    def _names(self) -> set[str]:
        if not self._paths("_KEY_ORDER", _CATALOG):
            return set()
        for node in self._tree(_CATALOG).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_KEY_ORDER" for t in node.targets
            ):
                return set(ast.literal_eval(node.value))
        raise ValueError(f"{_CATALOG}: tool order is missing")

    def _imported(
        self, path: str, node: ast.ImportFrom, name: str, seen: frozenset
    ) -> set[tuple[str, Function]]:
        for alias in node.names:
            if (alias.asname or alias.name) != name:
                continue
            stem = path.removesuffix(".py").replace("/", ".")
            module = resolve_name("." * node.level + (node.module or ""), stem.rpartition(".")[0])
            stem = module.replace(".", "/")
            for target in (f"{stem}.py", f"{stem}/__init__.py"):
                if target not in self.trees:
                    data = self.blobs.get(self.revision, target)
                    if data is None:
                        continue
                    self.trees[target] = ast.parse(data, filename=target)
                return self._resolve(target, (self.trees[target],), ast.Name(id=alias.name), seen)
        return set()

    def _resolve(
        self, path: str, scopes: tuple[ast.AST, ...], value: ast.AST, seen: frozenset = frozenset()
    ) -> set[tuple[str, Function]]:
        if isinstance(value, ast.IfExp):
            return (self._resolve(path, scopes, value.body, seen)
                    | self._resolve(path, scopes, value.orelse, seen))
        if isinstance(value, ast.Call):
            if isinstance(value.func, ast.Attribute):
                return self._resolve(path, scopes, value.args[0], seen) if value.args else set()
            tools = set()
            for module, factory in self._resolve(path, scopes, value.func, seen):
                outer = (self._tree(module),) if module != path else scopes
                for node in _in_scope(factory):
                    if isinstance(node, ast.Return) and node.value is not None:
                        tools.update(self._resolve(module, (*outer, factory), node.value, seen))
            return tools
        if not isinstance(value, ast.Name):
            return set()
        for index in range(len(scopes) - 1, -1, -1):
            scope = scopes[index]
            key = (path, scope, value.id)
            if key in seen:
                continue
            resolved = set()
            for node in _in_scope(scope):
                if isinstance(node, _FUNCTION) and node.name == value.id:
                    resolved.add((path, node))
                elif isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == value.id for t in node.targets
                ):
                    resolved.update(
                        self._resolve(path, scopes[: index + 1], node.value, seen | {key})
                    )
                elif isinstance(node, ast.ImportFrom):
                    resolved.update(self._imported(path, node, value.id, seen | {key}))
            if resolved:
                return resolved
        return set()

    @cached_property
    def lines(self) -> dict[str, set[int]]:
        found: dict[str, set[int]] = defaultdict(set)
        for path in self._paths("toolkit.spec import", "nora") + self._paths("ToolSpec(", "nora"):
            if not path.endswith(".py"):
                continue
            tree = self._tree(path)
            parent = {
                child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                if node.func.id == "_spec" and len(node.args) >= 2:
                    name, call = node.args[:2]
                elif node.func.id == "ToolSpec":
                    keywords = {kw.arg: kw.value for kw in node.keywords}
                    name, call = keywords.get("name"), keywords.get("call")
                else:
                    continue
                tool = _named(tree, name)
                if tool is None or call is None:
                    continue
                if tool not in self._names and not _declares_tool(tree, node, tool):
                    continue
                scopes: list[ast.AST] = [tree]
                current = parent.get(node)
                while current is not None:
                    if isinstance(current, _FUNCTION):
                        scopes.insert(1, current)
                    current = parent.get(current)
                for module, function in self._resolve(path, tuple(scopes), call):
                    found[module].add(function.lineno)
        for module, function in self._plugin_tools():
            found[module].add(function.lineno)
        return found

    def _plugin_tools(self) -> Iterator[tuple[str, Function]]:
        """Callables a plugin builds in `plugin.py` for its `catalog.py` `NativeTool`s."""
        for path in self._paths("NativeTool(", "plugins"):
            if not path.endswith("/catalog.py"):
                continue
            declared = {
                _string(key)
                for node in ast.walk(self._tree(path)) if isinstance(node, ast.Dict)
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                and value.func.id == "NativeTool"
            }
            plugin = path.removesuffix("catalog.py") + "plugin.py"
            data = self.blobs.get(self.revision, plugin)
            if data is None:
                continue
            tree = ast.parse(data, filename=plugin)
            for outer in ast.walk(tree):
                if not isinstance(outer, _FUNCTION):
                    continue
                for node in _in_scope(outer):
                    if not isinstance(node, ast.Dict):
                        continue
                    for key, value in zip(node.keys, node.values, strict=True):
                        if _string(key) in declared and isinstance(value, ast.Lambda):
                            yield from self._resolve(plugin, (tree, outer), value.body)
