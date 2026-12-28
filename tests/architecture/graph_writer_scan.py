"""Find every direct write of a graph table; one is left out only if its table is proven another.
Out of sight: `getattr`, star imports, helpers from `scripts`, what another module changes, SQL in
files or with its keywords in separate strings, DDL, migrations, scripts nothing runs. An unknown
object's method counts only in a module that imports from `nora.memory` or `nora.infra.sql`.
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
from nora.infra.sql.metadata import METADATA
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES, NON_GRAPH_TABLES
from tests.architecture.graph_sql_literal_bindings import (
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
_REACH = ("nora.memory", "nora.infra.sql")
_GROWS = {"add", "append", "insert", "extend", "update", "setdefault"}
_SAME_TABLE = {"alias", "to_metadata", "name", "fullname"}
_SAME_ITEMS = {"sorted", "reversed", "tuple", "list", "set", "frozenset", "MappingProxyType"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_NAME = r"(?:ONLY\s+)?(?:[^\s,();`]+|$)"  # Whatever stands there: only a plain name is placed.
_NAMES = rf"({_NAME}(?:\s*,\s*{_NAME})*)"
_STATEMENTS = tuple((action, re.compile(pattern, re.I)) for action, pattern in (
    ("insert", rf"\b(?:insert|merge)\s+into\b\s*{_NAMES}"),
    ("insert", rf"\bcopy\s+{_NAMES}\s*(?:\([^)]*\)\s*)?from\b"),
    ("update", rf"\bupdate\s+{_NAMES}\s+(?:(?:as\s+)?[\w\"]+\s+)?set\b"),
    ("update", rf"(?-i:\bUPDATE)\s+{_NAMES}\s*$"),  # The rest is put on elsewhere.
    ("delete", rf"\b(?:delete\s+from|truncate(?:\s+table)?)\b\s*{_NAMES}"),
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
        self.imports = _import_references(
            module, ast.Module(body=[*imports, *tree.body], type_ignores=[]))
        self.reaches_graph = any(origin.startswith(_REACH) for origin, _ in self.imports.values())
        self.sqlalchemy = {
            alias.asname or alias.name.partition(".")[0]: alias.name
            for node in imports for alias in node.names
            if (node.module or "" if isinstance(node, ast.ImportFrom) else alias.name)
            .startswith("sqlalchemy")
        }
        self.values: dict[tuple[str, str], list[_At]] = {}
        self.grown: dict[str, list[_At]] = {}  # What a name was given besides, in any scope.
        for node in walked(tree):
            owner = _owner(node, self.parents, self.symbols)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    self._bind(target, _At(self, owner, node.value))
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                self._bind(node.target, _At(self, owner, node.value))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                self._bind(node.target, _At(self, owner, node.iter, (None,)))
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                self._bind(node.optional_vars, _At(self, owner, node))
            elif isinstance(node, (ast.arg, ast.MatchAs)):
                name = node.arg if isinstance(node, ast.arg) else node.name
                if name and name not in self.parameters(owner):  # A lambda's, `*args`, a `case`.
                    self._bind(ast.Name(name), _At(self, owner, node))
            elif isinstance(node, ast.AugAssign):
                self._grow(dotted_name(node.target), _At(self, owner, node.value))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    self._grow(name, _At(self, owner, node))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                    node.func.attr in _GROWS):
                self._grow(dotted_name(node.func.value), _At(self, owner, (
                    ast.List(elts=node.args[-1:]) if node.func.attr in {"add", "append", "insert"}
                    else node.args[-1] if node.args else node)))

    def _grow(self, name: str, value: _At) -> None:
        self.grown.setdefault(name, []).append(value)

    def _bind(self, target: ast.AST, value: _At) -> None:
        if isinstance(target, ast.Subscript):
            self._grow(dotted_name(target.value), value._replace(
                node=ast.Dict(keys=[target.slice], values=[value.node]), steps=()))
        if isinstance(target, (ast.Tuple, ast.List)):
            for index, part in enumerate(target.elts):
                self._bind(part, value._replace(steps=(*value.steps, index)))
            return
        if isinstance(target, ast.Attribute):  # Set from outside, or by another class.
            self._grow(f"self.{target.attr}", value)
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

class _Scan:
    def __init__(self, modules: dict[str, ast.Module]) -> None:
        self.sources = {name: _Source(name, tree) for name, tree in modules.items()}
        self.functions = {f"{source.module.removesuffix('.__init__')}.{name}"
                          for source in self.sources.values() for name in source.functions}
        self.uses: dict[str, list[tuple[_Source, ast.Name | ast.Attribute]]] = {}
        for source in self.sources.values():
            for node in walked(source.tree):
                if isinstance(node, (ast.Name, ast.Attribute)):
                    called = self._origin(source, dotted_name(node)).rpartition(".")[2]
                    self.uses.setdefault(called or node.attr, []).append((source, node))

    def _origin(self, source: _Source, name: str) -> str:
        """The full name behind a local one, through every module that passes it on."""
        for _ in range(9):
            root, dot, rest = name.partition(".")
            if name in source.imports:
                module, name = source.imports[name]
            elif root in source.imports:
                module, first = source.imports[root]
                name = f"{first}{dot}{rest}"
            elif root in source.sqlalchemy:
                return f"sqlalchemy.{source.sqlalchemy[root]}{dot}{rest}"
            else:
                return f"{source.module.removesuffix('.__init__')}.{name}"
            while (found := self._module(module)) is None:
                module, _, outer = module.rpartition(".")
                if not module:
                    return name
                name = f"{outer}.{name}"
            source = found
        return name

    def _module(self, name: str) -> _Source | None:
        return self.sources.get(name) or self.sources.get(f"{name}.__init__")

    def _action(self, source: _Source, owner: str, node: ast.AST) -> tuple[str, ast.AST] | None:
        """The action and target of a SQLAlchemy write: `sa.insert(T)` or `T.insert()`."""
        parent = source.parents.get(node)
        if isinstance(node, (ast.Name, ast.Attribute)):
            root, _, last = self._origin(source, dotted_name(node)).rpartition(".")
            called = isinstance(parent, ast.Call) and parent.func is node
            if last in _ACTIONS and isinstance(node, ast.Attribute) and not called and (
                    not root.startswith("sqlalchemy")):
                return last, node.value
            if last not in _ACTIONS or not root.startswith("sqlalchemy"):
                return None
            if not isinstance(parent, ast.Call) or parent.func is not node:
                return last, node  # Handed on as a value: whoever calls it names the table.
            return last, parent.args[0] if parent.args else next(
                (word.value for word in parent.keywords if word.arg == "table"), parent)
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            return None
        # A table's own methods take no argument and are not awaited; anything else is no table's.
        if (node.func.attr not in _ACTIONS or node.args or node.keywords
                or isinstance(parent, ast.Await)
                or self._origin(source, dotted_name(node.func)).startswith("sqlalchemy.")):
            return None
        return node.func.attr, node.func.value

    def _bound(self, at: _At, name: str) -> list[_At] | _Given | None:
        """What a name stands for where it is used, from the innermost scope outwards."""
        source, owner = at.source, at.owner
        while True:
            scope = owner or "<module>"
            found = source.values.get((scope, name), [])
            found = [*found, *source.grown.get(name, ())] if found else found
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
            other = self._module(origin)
            if other is not None and other is not source:
                return self._bound(_At(other, "<module>", at.node), original)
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
        if isinstance(node, ast.DictComp):  # Its loop names stand for every item at once.
            return [at._replace(node=node.value if values else node.key)]
        if isinstance(node, ast.IfExp):
            return every([at._replace(node=node.body), at._replace(node=node.orelse)])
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
            return {_Given(at.owner, node.arg) if node.arg in at.source.parameters(at.owner)
                    else UNDECIDED}
        if isinstance(node, ast.Constant):
            return {str(node.value)}
        if isinstance(node, ast.IfExp):
            return every([at._replace(node=node.body), at._replace(node=node.orelse)])
        if isinstance(node, ast.BoolOp):
            return every([at._replace(node=value) for value in node.values])
        if isinstance(node, ast.Subscript):
            if dotted_name(node.value).rpartition(".")[2] == "tables":
                named = every([at._replace(node=node.slice)])
                return {name if isinstance(name, _Given) or name in METADATA.tables
                        else UNDECIDED for name in named}
            return every(self._items(at._replace(node=node.value), seen, values=True))
        if isinstance(node, ast.Call):
            called = dotted_name(node.func).rpartition(".")[2]
            if called in {"table", "Table"} and node.args and self._origin(
                    at.source, dotted_name(node.func)).startswith("sqlalchemy."):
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
                if write := self._action(source, owner, node):
                    tables = self.tables(_At(source, owner, write[1])) or {UNDECIDED}
                    if not source.reaches_graph and write[1] is getattr(
                            getattr(node, "func", node), "value", None):
                        tables = tables - {UNDECIDED}  # Any object's `update`, far from the graph.
                    if tables:
                        yield source, owner, write[0], tables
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
            if isinstance(node, ast.BinOp):
                between = "" if isinstance(node.op, ast.Add) else "\n"
                return written(node.left) + between + written(node.right)
            holes.append(node.value if isinstance(node, ast.FormattedValue) else node)
            return f"<{len(holes) - 1}>"

        text = written(at.node)
        for action, statement in _STATEMENTS:
            for match in statement.finditer(text):
                for target in match.group(1).split(","):
                    name = target.strip().rpartition(" ")[2].rpartition(".")[2].strip('"')
                    hole = re.fullmatch(r"<(\d+)>", name)
                    yield action, self.tables(
                        at._replace(node=holes[int(hole[1])])) if hole else {name}

    def writes(self) -> Counter[Write]:
        found: Counter[Write] = Counter()
        helpers: dict[tuple[str, str, str, str], set[tuple[str, ...]]] = {}
        placed: set[tuple[str, ...]] = set()
        pending: list[tuple[str, str, str, str]] = []

        def record(
            source: _Source, owner: str, action: str, tables: set[str | _Given],
            helper: tuple[str, str, str, str] | None = None,
        ) -> None:
            for table in tables or {UNDECIDED}:
                if isinstance(table, _Given):
                    given = (source.module, *table, action)
                    if given not in helpers:
                        helpers[given] = set()
                        pending.append(given)
                    if helper is not None:
                        helpers[given].add(helper)
                    continue
                if helper is not None:
                    placed.add(helper)
                name = table.rpartition(".")[2].strip('"').lower()
                if name in GRAPH_TABLES or not name.isidentifier() or name == UNDECIDED:
                    name = name if name in GRAPH_TABLES else UNDECIDED
                    found[Write(source.module, owner, action, name)] += 1

        for write in self.authored():
            record(*write)
        while pending:
            module, symbol, parameter, action = helper = pending.pop()
            for source, owner, handed in self._handed(module, symbol, parameter):
                record(source, owner, action, handed, helper)
        reached = list(placed)
        while reached:  # A helper is accounted for once some caller of it names a table.
            for lower in helpers.get(reached.pop(), ()):
                if lower not in placed:
                    placed.add(lower)
                    reached.append(lower)
        for module, symbol, _, action in helpers.keys() - placed:
            found[Write(module, symbol, action, UNDECIDED)] += 1
        return found

    def _handed(
        self, module: str, symbol: str, parameter: str,
    ) -> Iterator[tuple[_Source, str, set[str | _Given]]]:
        """What each use of a helper hands it as the table."""
        home, called = self.sources[module], symbol.removesuffix(".__init__")
        full = f"{module.removesuffix('.__init__')}.{called}"
        for source, use in self.uses.get(called.rpartition(".")[2], ()):
            owner, call = _owner(use, source.parents, source.symbols), source.parents.get(use)
            certain = self._is(source, owner, use, full)
            if certain is False:
                continue
            given = None  # Handed on as a value: whoever calls it is out of sight.
            if isinstance(call, ast.Call) and call.func is use:
                given = self._argument(home, symbol, parameter, _At(source, owner, call), full)
                if given is None and not certain:
                    continue
            handed = {UNDECIDED} if given is None else self.tables(given) or {UNDECIDED}
            if not certain and not source.reaches_graph:
                handed = handed - {UNDECIDED}
            if handed:
                yield source, owner, handed

    def _is(self, source: _Source, owner: str, use: ast.AST, full: str) -> bool | None:
        """Whether a name is this function; None where only its last part says so."""
        name, module = dotted_name(use), source.module.removesuffix(".__init__")
        origin = self._origin(source, name)
        if origin == full:
            return True
        within = [f"{module}.{owner.rsplit('.', n)[0]}" for n in range(owner.count(".") + 1)]
        if isinstance(use, ast.Name):
            return any(f"{at}.{name}" == full for at in within)
        if name.startswith(("self.", "cls.")):
            own = [f"{at}.{use.attr}" for at in within if f"{at}.{use.attr}" in self.functions]
            return full in own if own else None
        return False if origin in self.functions else None

    def _argument(
        self, home: _Source, symbol: str, parameter: str, at: _At, full: str,
    ) -> _At | None:
        """What a call gives a parameter, or its default; None when the call does not fit."""
        call, args = at.node, home.functions[symbol].args
        seen = next((n for n, arg in enumerate(call.args) if isinstance(arg, ast.Starred)),
                    len(call.args))
        hidden = seen < len(call.args) or any(word.arg is None for word in call.keywords)
        names = [arg.arg for arg in (*args.posonlyargs, *args.args)]
        usual = dict(zip(names[::-1], args.defaults[::-1], strict=False)) | {
            arg.arg: value for arg, value in zip(args.kwonlyargs, args.kw_defaults, strict=True)}
        through_class = self._origin(at.source, dotted_name(call.func)) == full == (
            f"{home.module.removesuffix('.__init__')}.{symbol}")
        if names[:1] == ["cls"] or (names[:1] == ["self"] and not through_class):
            names = names[1:]
        given = dict(zip(names, call.args[:seen], strict=False)) | {
            word.arg: word.value for word in call.keywords}
        known = {*names, *(arg.arg for arg in args.kwonlyargs)}
        if (seen > len(names) and not args.vararg) or (
                given.keys() - known - {None} and not args.kwarg) or (not hidden and any(
                name not in given and usual.get(name) is None for name in known)):
            return None
        return at._replace(node=given[parameter]) if parameter in given else (
            at if hidden else _At(home, "<module>", usual[parameter]))


def scan_writes(modules: dict[str, ast.Module]) -> Counter[Write]:
    return _Scan({name: tree for name, tree in modules.items()
                  if not name.startswith("nora.infra.sql.migrations.")}).writes()
