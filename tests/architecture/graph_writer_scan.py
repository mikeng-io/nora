"""Find every direct write of a graph table: a function that authors an INSERT, UPDATE or DELETE
of one, or hands one to a helper that writes it. The reader scan asks whether a statement mentions
the graph; a write needs the table it changes, followed here through imports, aliases, values and
loops. One that cannot be followed is a site too, undecided. Migrations are left out, as there.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from collections import Counter
from collections.abc import Iterator
from functools import cache
from typing import NamedTuple

import sqlalchemy as sa

from nora.infra import sql
from nora.infra.sql import cognitive_graph_schema
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES, NON_GRAPH_TABLES
from tests.architecture.graph_sql_literal_bindings import (
    SQL_EXECUTES,
    _import_references,
    _owner,
    _symbols,
    dotted_name,
    parents_of,
    walked,
)

UNDECIDED = "undecided"
GRAPH_TABLES = (
    frozenset(ITEM_SOURCES) | frozenset(AGGREGATE_FAMILIES)
    | {name for name, reason in NON_GRAPH_TABLES.items() if reason in {"graph kind", "derived"}}
    | {table.name for table in vars(cognitive_graph_schema).values() if isinstance(table, sa.Table)}
)
_ACTIONS = {"insert", "update", "delete"}
_SAME_TABLE = {"alias", "to_metadata", "name", "fullname"}
_SAME_ITEMS = {"sorted", "reversed", "tuple", "list", "set", "frozenset", "MappingProxyType"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_NAME = r'(?:ONLY\s+)?(?:"?\w+"?\.)?"?(?:<\d+>|\w+|\{\w*\}|%s|$)"?'
_NAMES = rf"({_NAME}(?:\s*,\s*{_NAME})*)"
_STATEMENTS = tuple((action, re.compile(pattern, re.I)) for action, pattern in (
    ("insert", rf"\b(?:insert|merge)\s+into\s+{_NAMES}"),
    ("insert", rf"\bcopy\s+{_NAMES}\s*(?:\([^)]*\)\s*)?from\b"),
    ("update", rf"\bupdate\s+{_NAMES}\s+(?:(?:as\s+)?\w+\s+)?set\b"),
    ("delete", rf"\b(?:delete\s+from|truncate(?:\s+table)?)\s+{_NAMES}"),
))


class Write(NamedTuple):
    module: str
    symbol: str
    action: str
    table: str


class _Given(NamedTuple):
    """The table is whatever the caller of this function hands over."""

    symbol: str
    parameter: str


class _At(NamedTuple):
    """An expression where it stands, and the steps from its value to the part that is meant."""

    source: _Source
    owner: str
    node: ast.AST
    steps: tuple[int | None, ...] = ()  # An index into a tuple, or None for each item.


@cache
def _table_names() -> dict[str, str]:
    """The table behind each name the schema modules give one."""
    return {
        key: value.name
        for module in pkgutil.iter_modules(sql.__path__, f"{sql.__name__}.")
        if "schema" in module.name
        for key, value in vars(importlib.import_module(module.name)).items()
        if isinstance(value, sa.Table)
    }


class _Source:
    def __init__(self, module: str, tree: ast.Module) -> None:
        self.module, self.tree, self.parents = module, tree, parents_of(tree)
        self.symbols = dict(_symbols(tree))
        self.functions = {name: node for node, name in self.symbols.items()
                          if isinstance(node, _FUNCTIONS)}
        imports = [node for node in walked(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.imports = _import_references(module, ast.Module(body=imports, type_ignores=[]))
        self.sqlalchemy = {
            alias.asname or alias.name.partition(".")[0]: alias.name
            for node in imports for alias in node.names
            if (node.module or "" if isinstance(node, ast.ImportFrom) else alias.name)
            .startswith("sqlalchemy")
        }
        self.values: dict[tuple[str, str], list[_At]] = {}
        for node in walked(tree):
            owner = _owner(node, self.parents, self.symbols)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    self._bind(target, _At(self, owner, node.value))
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                self._bind(node.target, _At(self, owner, node.value))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                self._bind(node.target, _At(self, owner, node.iter, (None,)))

    def _bind(self, target: ast.AST, value: _At) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            for index, part in enumerate(target.elts):
                self._bind(part, value._replace(steps=(*value.steps, index)))
            return
        name, owner = dotted_name(target), value.owner
        if name.startswith("self."):
            owner = owner.rpartition(".")[0]
        if name:
            self.values.setdefault((owner, name), []).append(value)

    def parameters(self, symbol: str) -> list[str]:
        if (function := self.functions.get(symbol)) is None:
            return []
        args = function.args
        names = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
        return names[1:] if names[:1] in (["self"], ["cls"]) else names

    def action(self, call: ast.Call) -> tuple[str, ast.AST] | None:
        """The action and target of a SQLAlchemy write: `sa.insert(T)` or `T.insert()`."""
        name = dotted_name(call.func)
        root, _, last = name.rpartition(".")
        if (root or name).partition(".")[0] in self.sqlalchemy:
            last = last if root else self.sqlalchemy[name]
            target = call.args[0] if call.args else next(
                (word.value for word in call.keywords if word.arg == "table"), None)
            return (last, target) if last in _ACTIONS and target is not None else None
        if not isinstance(call.func, ast.Attribute) or call.func.attr not in _ACTIONS or call.args:
            return None
        parent = self.parents.get(call)
        executed = isinstance(parent, ast.Attribute) or (
            isinstance(parent, ast.Call) and dotted_name(parent.func).rpartition(".")[2]
            in SQL_EXECUTES)
        return (call.func.attr, call.func.value) if executed and not call.keywords else None


class _Scan:
    def __init__(self, modules: dict[str, ast.Module]) -> None:
        self.sources = {name: _Source(name, tree) for name, tree in modules.items()}
        self.calls: dict[str, list[tuple[_Source, ast.Call]]] = {}
        for source in self.sources.values():
            for node in walked(source.tree):
                if isinstance(node, ast.Call):
                    called = getattr(node.func, "attr", None) or getattr(node.func, "id", "")
                    self.calls.setdefault(called, []).append((source, node))

    def _bound(self, at: _At, name: str) -> list[_At] | _Given | None:
        """What a name stands for where it is used, from the innermost scope outwards."""
        source, owner = at.source, at.owner
        while True:
            scope = owner or "<module>"
            found = source.values.get((scope, name), [])
            if name in source.parameters(scope):
                return _Given(scope, name) if not found else [
                    *found, at._replace(owner=scope, node=ast.arg(name), steps=())]
            if found:
                return found
            if scope == "<module>":
                break
            owner = owner.rpartition(".")[0]
        if name in source.imports:
            origin, original = source.imports[name]
            if origin in self.sources and origin != source.module:
                return self._bound(_At(self.sources[origin], "<module>", at.node), original)
        return None

    def _items(self, at: _At, seen: set[object], values: bool = False) -> list[_At] | None:
        """The items of a collection, or a mapping's values; None when they are not in sight."""
        node = at.node
        if (key := (id(node), at.steps, values)) in seen:
            return []
        seen.add(key)

        def every(parts: list[_At]) -> list[_At] | None:
            found = [self._items(part, seen, values) for part in parts]
            return None if None in found else [item for part in found for item in part or ()]

        if at.steps:
            parts = self._parts(at, seen)
            return None if parts is None else every(parts)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            whole = [at._replace(node=part.value) for part in node.elts
                     if isinstance(part, ast.Starred)]
            rest = every(whole)
            return None if rest is None else rest + [
                at._replace(node=part) for part in node.elts if not isinstance(part, ast.Starred)]
        if isinstance(node, ast.Dict):
            rest = every([at._replace(node=value) for key, value
                          in zip(node.keys, node.values, strict=True) if key is None])
            return None if rest is None else rest + [
                at._replace(node=value if values else key)
                for key, value in zip(node.keys, node.values, strict=True) if key is not None]
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return [at._replace(node=node.elt)]  # Its loop names stand for every item at once.
        if isinstance(node, ast.DictComp):
            return [at._replace(node=node.value if values else node.key)]
        if isinstance(node, ast.IfExp):
            return every([at._replace(node=node.body), at._replace(node=node.orelse)])
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.BitOr)):
            return every([at._replace(node=node.left), at._replace(node=node.right)])
        if isinstance(node, ast.Call):
            called = dotted_name(node.func).rpartition(".")[2]
            if called in _SAME_ITEMS and node.args:
                return self._items(at._replace(node=node.args[0]), seen, values)
            if isinstance(node.func, ast.Attribute) and called in {"items", "values", "keys"}:
                mapping = at._replace(node=node.func.value)
                keys = self._items(mapping, set(seen))
                held = self._items(mapping, set(seen), values=True)
                if keys is None or held is None:
                    return None
                return {"keys": keys, "values": held, "items": [
                    key._replace(node=ast.Tuple(elts=[key.node, value.node]))
                    for key, value in zip(keys, held, strict=True)]}[called]
            return None
        if name := dotted_name(node):
            bound = self._bound(at, name)
            return None if bound is None or isinstance(bound, _Given) else every(bound)
        return None

    def _parts(self, at: _At, seen: set[object]) -> list[_At] | None:
        """Take the first step into a value: each of its items, or the one at an index."""
        step, *rest = at.steps
        whole = at._replace(steps=())
        if step is None:
            found = self._items(whole, seen)
            return None if found is None else [
                item._replace(steps=(*item.steps, *rest)) for item in found]
        if isinstance(at.node, (ast.Tuple, ast.List)) and step < len(at.node.elts):
            return [at._replace(node=at.node.elts[step], steps=tuple(rest))]
        if isinstance(at.node, ast.Subscript):  # One of a mapping's values, whichever it is.
            held = self._items(whole._replace(node=at.node.value), seen, values=True)
            return None if held is None else [
                item._replace(steps=(*item.steps, *at.steps)) for item in held]
        return None

    def tables(self, at: _At, seen: set[object] | None = None) -> set[str | _Given]:
        """The tables an expression may stand for."""
        node = at.node
        seen = set() if seen is None else seen
        if (key := (id(node), at.steps)) in seen:
            return set()
        seen.add(key)

        def every(parts: list[_At] | None) -> set[str | _Given]:
            if parts is None:
                return {UNDECIDED}
            return set().union(*(self.tables(part, seen) for part in parts))

        if at.steps:
            return every(self._parts(at, seen))
        if isinstance(node, ast.arg):
            return {_Given(at.owner, node.arg)}
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else {UNDECIDED}
        if isinstance(node, ast.IfExp):
            return every([at._replace(node=node.body), at._replace(node=node.orelse)])
        if isinstance(node, ast.Subscript):
            if dotted_name(node.value).rpartition(".")[2] == "tables":
                return every([at._replace(node=node.slice)])
            return every(self._items(at._replace(node=node.value), seen, values=True))
        if isinstance(node, ast.Call):
            called = dotted_name(node.func).rpartition(".")[2]
            if called in {"table", "Table"} and node.args:
                return every([at._replace(node=node.args[0])])
            if isinstance(node.func, ast.Attribute) and called in _SAME_TABLE:
                return every([at._replace(node=node.func.value)])
            return {UNDECIDED}
        name = dotted_name(node)
        _, original = at.source.imports.get(name, ("", name.rpartition(".")[2]))
        bound = self._bound(at, name) if name else None
        if isinstance(bound, _Given):
            return {bound}
        if bound is None and original in _table_names():
            return {_table_names()[original]}
        if bound is None and isinstance(node, ast.Attribute) and node.attr in _SAME_TABLE:
            return every([at._replace(node=node.value)])
        found = every(bound)
        return {_table_names()[original]} if (
            UNDECIDED in found and original in _table_names()) else found

    def authored(self) -> Iterator[tuple[_Source, str, str, set[str | _Given]]]:
        for source in self.sources.values():
            for node in walked(source.tree):
                owner = _owner(node, source.parents, source.symbols)
                if isinstance(node, ast.Call) and (write := source.action(node)):
                    yield source, owner, write[0], self.tables(_At(source, owner, write[1]))
                elif isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    parent = source.parents.get(node)
                    if isinstance(parent, (ast.JoinedStr, ast.BinOp, ast.Expr)):
                        continue  # Part of a longer text, or a docstring.
                    yield from ((source, owner, action, tables)
                                for action, tables in self._text(_At(source, owner, node)))

    def _text(self, at: _At) -> Iterator[tuple[str, set[str | _Given]]]:
        holes: list[ast.AST] = []

        def written(node: ast.AST) -> str:
            if isinstance(node, ast.Constant):
                return node.value if isinstance(node.value, str) else ""
            if isinstance(node, ast.JoinedStr):
                return "".join(map(written, node.values))
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                return written(node.left) + written(node.right)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
                return written(node.left)
            holes.append(node.value if isinstance(node, ast.FormattedValue) else node)
            return f"<{len(holes) - 1}>"

        text = written(at.node)
        for action, statement in _STATEMENTS:
            for match in statement.finditer(text):
                for target in match.group(1).split(","):
                    name = target.strip().rpartition(" ")[2].rpartition(".")[2].strip('"').lower()
                    if name.startswith("<"):
                        yield action, self.tables(at._replace(node=holes[int(name[1:-1])]))
                    else:
                        yield action, {name if name.isidentifier() else UNDECIDED}

    def writes(self) -> Counter[Write]:
        found: Counter[Write] = Counter()
        helpers: dict[tuple[str, str, str], set[str]] = {}
        pending: list[tuple[str, str, str, str]] = []

        def record(source: _Source, owner: str, action: str, tables: set[str | _Given]) -> None:
            for table in tables:
                if isinstance(table, _Given):
                    actions = helpers.setdefault((source.module, *table), set())
                    if action not in actions:
                        actions.add(action)
                        pending.append((source.module, *table, action))
                elif table in GRAPH_TABLES or table == UNDECIDED:
                    found[Write(source.module, owner, action, table)] += 1

        for write in self.authored():
            record(*write)
        while pending:
            module, symbol, parameter, action = pending.pop()
            for source, owner, handed in self._handed(module, symbol, parameter):
                record(source, owner, action, handed)
        return found

    def _handed(
        self, module: str, symbol: str, parameter: str,
    ) -> Iterator[tuple[_Source, str, set[str | _Given]]]:
        """What each call of a helper hands it as the table."""
        index = self.sources[module].parameters(symbol).index(parameter)
        for source, call in self.calls.get(symbol.rpartition(".")[2], ()):
            called = dotted_name(call.func)
            local = source.module == module and called.rpartition(".")[0] in {"", "self", "cls"}
            certain = local or source.imports.get(called) == (module, symbol)
            given = call.args[index] if len(call.args) > index else next(
                (word.value for word in call.keywords if word.arg == parameter), None)
            owner = _owner(call, source.parents, source.symbols)
            if given is None or not (certain or "." in symbol):
                continue
            handed = self.tables(_At(source, owner, given))
            # Another object's method may only share the name: then the table has to show.
            if certain or handed <= GRAPH_TABLES or "table" in ast.unparse(given).lower():
                yield source, owner, handed


def scan_writes(modules: dict[str, ast.Module]) -> Counter[Write]:
    return _Scan({name: tree for name, tree in modules.items()
                  if not name.startswith("nora.infra.sql.migrations.")}).writes()
