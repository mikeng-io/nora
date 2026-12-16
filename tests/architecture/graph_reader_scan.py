"""Find graph SQL sites, resolving local bindings and exported builders."""

from __future__ import annotations

import ast
import copy
import hashlib
import re
from collections import Counter
from collections.abc import Callable
from functools import cache, cached_property
from typing import NamedTuple

from nora.infra.sql import cognitive_graph_schema, schema
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from tests.architecture.graph_schema_access import require_static_schema_access
from tests.architecture.graph_sql_catalogs import _Catalog, catalog_parameters, imported_catalogs
from tests.architecture.graph_sql_literal_bindings import (
    SQL_EXECUTES,
    SQL_TARGET,
    _owner,
    _scoped_nodes,
    _symbols,
    closed_statement_iterators,
    dotted_name,
    finite_sql_text,
    function_import_references,
    function_sql_imports,
    guarded_sql_parameters,
    imported_sql_bindings,
    is_column_collection,
    is_text_call,
    local_literal_parameters,
    local_typed_parameters,
    raw_sql_boundary,
    reads_graph_sql,
    reads_named_relation,
    resolve_literal_use,
    sql_argument,
    sql_object_builders,
    sqlalchemy_constructors,
    tuple_bindings,
    wrapped_graph_sql,
)
from tests.architecture.test_graph_reads_apply_visibility import (
    SHARED_VISIBILITY_CALLS,
    applies_visibility,
)

_TABLES = (
    frozenset(AGGREGATE_FAMILIES)
    | frozenset(ITEM_SOURCES)
    | {
        "registry",
        "claim",
        "intention",
        "entity",
        "edge",
        "graph_search",
        "row_history",
        "graph_stimulus",
        "graph_stimulus_claim",
        "debrief_obligation",  # Retained for scans of the historical bootstrap.
        "expired_coverage",
        "graph_replay_ready_input",
        "graph_replay_unknown_input",
        "graph_replay_ready_state",
        "graph_replay_receipt",
        "graph_replay_receipt_input",
        "graph_restore_revocation",
        "graph_claim_revocation",
        "graph_aggregate_revocation",
    }
)
_NAMES = frozenset(
    key
    for module in (schema, cognitive_graph_schema)
    for key, value in vars(module).items()
    if getattr(value, "name", None) in _TABLES
) | frozenset(name.upper() for name in _TABLES)
_SQL_TABLE_NAMES = {
    key: value.name
    for module in (schema, cognitive_graph_schema)
    for key, value in vars(module).items()
    if isinstance(value, schema.sa.Table)
}
_SQL_REVOCATION = re.compile(r"\bNOT\s+(?:public\.)?nora_graph_revoked\s*\(", re.I)
_GRAPH_SELECT = {"select", "exists"}
_MUTATIONS = {"insert", "update", "delete"}
_CATALOG = {"pg_get_serial_sequence", "nextval", "to_regclass", "to_regtype"}


class Site(NamedTuple):
    module: str
    symbol: str
    fingerprint: str


def _callee(expr: ast.AST) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return ""


def _fingerprint(node: ast.AST) -> str:
    return hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()[:20]


_DOCUMENTED = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def owner_fingerprint(node: ast.AST) -> str:
    """Hash a pinned owner without its docstrings, so a comment edit keeps its pin."""
    bare = copy.deepcopy(node)
    for part in ast.walk(bare):
        if isinstance(part, _DOCUMENTED) and ast.get_docstring(part, clean=False) is not None:
            part.body = part.body[1:]
    return _fingerprint(bare)


def _sql(node: ast.AST, strings: dict[str, str]) -> str:
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return strings.get(dotted_name(node), "")
    if isinstance(node, ast.FormattedValue):
        return " __dynamic_graph_table__ "
    if isinstance(node, ast.JoinedStr):
        return "".join(_sql(part, strings) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _sql(node.left, strings), _sql(node.right, strings)
        return left + right if left and right else ""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return re.sub(r"%[sr]", " __dynamic_graph_table__ ", _sql(node.left, strings))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("format", "format_map")):
        return re.sub(r"\{[^}]*\}", " __dynamic_graph_table__ ", _sql(node.func.value, strings))
    return ""


def _raw_graph_read(text: str) -> bool:
    return reads_graph_sql(text, _TABLES)


class _Bindings:
    def __init__(self, nodes: list[ast.AST], summaries: set[str], *, resolve_aliases: bool) -> None:
        self.tables = set(_NAMES)
        self.builders = set(_GRAPH_SELECT)
        self.text_builders: set[str] = set()
        self.sqlalchemy_imports: set[str] = set()
        self.writes = set(_MUTATIONS)
        self.nodes = nodes
        self.summaries = summaries
        self.table_parameters: set[str] = set()
        self.strings: dict[str, str] = {}
        self.mutations: set[str] = set()
        self.values: dict[str, list[ast.AST]] = {}
        self.typed_parameters: set[str] = set()
        self.returns = [node.value for node in nodes if isinstance(node, ast.Return)
                        and node.value is not None]
        self.executions = [node for node in nodes if isinstance(node, ast.Call)
                           and _callee(node.func) in SQL_EXECUTES and node.args]
        for node in nodes:
            if isinstance(node, ast.Import):
                self.sqlalchemy_imports.update(
                    alias.asname or alias.name.split(".")[0] for alias in node.names
                    if alias.name.startswith("sqlalchemy")
                )
            elif isinstance(node, ast.ImportFrom):
                for imported in node.names:
                    if imported.name in self.tables:
                        self.tables.add(imported.asname or imported.name)
                    if node.module == "sqlalchemy" and imported.name in _GRAPH_SELECT:
                        self.builders.add(imported.asname or imported.name)
                    if (node.module or "").startswith("sqlalchemy") and imported.name == "text":
                        self.text_builders.add(imported.asname or imported.name)
                    if (
                        (node.module or "").startswith("sqlalchemy")
                        and imported.name in _MUTATIONS
                    ):
                        self.writes.add(imported.asname or imported.name)
            elif isinstance(node, ast.arg) and _callee(node.annotation) == "Table":
                self.tables.add(node.arg)
                self.table_parameters.add(node.arg)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.values.setdefault(target.id, []).append(node.value)
                    elif (resolve_aliases and isinstance(target, ast.Tuple)
                          and isinstance(node.value, (ast.Tuple, ast.IfExp))):
                        for name, value in tuple_bindings(target, node.value):
                            self.values.setdefault(name, []).append(value)
                    elif (
                        isinstance(target, (ast.Tuple, ast.List))
                        and isinstance(node.value, ast.Call)
                    ):
                        for element in target.elts:
                            if isinstance(element, ast.Name):
                                self.values.setdefault(element.id, []).append(node.value)
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.value is not None
            ):
                self.values.setdefault(node.target.id, []).append(node.value)
        for _ in range(12):
            before = len(self.tables), len(self.strings), len(self.mutations)
            for node in nodes:
                if isinstance(node, ast.Assign):
                    self._bind(node.targets, node.value)
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    self._bind([node.target], node.value)
            if before == (len(self.tables), len(self.strings), len(self.mutations)):
                break

    def _bind(self, targets: list[ast.AST], value: ast.AST) -> None:
        for target in targets:
            if (isinstance(target, (ast.Tuple, ast.List))
                    and isinstance(value, (ast.Tuple, ast.List))
                    and len(target.elts) == len(value.elts)):
                for element, rhs in zip(target.elts, value.elts, strict=True):
                    self._bind([element], rhs)
        names = [_callee(target) for target in targets if isinstance(target, ast.Name)]
        if self.graph(value):
            self.tables.update(names)
        if self.write_only(value):
            self.mutations.update(names)
        if text := _sql(value, self.strings):
            for name in names:
                self.strings.setdefault(name, text)

    def graph(self, node: ast.AST) -> bool:
        pending = [node]
        while pending:
            part = pending.pop()
            if isinstance(part, ast.Call) and _callee(part.func) in _CATALOG:
                continue
            if isinstance(part, (ast.Name, ast.Attribute)) and _callee(part) in self.tables:
                return True
            if isinstance(part, ast.Call) and (_callee(part.func) in self.summaries
                    or reads_named_relation(part, self, _TABLES)):
                return True
            if (
                isinstance(part, ast.Subscript)
                and _callee(part.value) == "tables"
                and (not isinstance(part.slice, ast.Constant) or part.slice.value in _TABLES)
            ):
                return True
            if (
                isinstance(part, ast.Call)
                and isinstance(part.func, ast.Attribute)
                and _callee(part.func.value) == "tables"
                and part.func.attr == "get"
                and (
                    not part.args
                    or not isinstance(part.args[0], ast.Constant)
                    or part.args[0].value in _TABLES
                )
            ):
                return True
            pending.extend(ast.iter_child_nodes(part))
        return False

    def write_only(self, node: ast.AST) -> bool:
        return _statement_root(node) in (self.writes | self.mutations)

    @cached_property
    def constructors(self) -> set[str]:
        return sqlalchemy_constructors(self.nodes, set(_SQL_TABLE_NAMES))

    @cached_property
    def finite_parameters(self) -> dict[str, list[ast.AST]]:
        return guarded_sql_parameters(self.nodes)

    @cached_property
    def iterated_statements(self) -> dict[str, tuple[ast.AST, ...]]:
        return closed_statement_iterators(self.nodes, self.values, self.constructors)


def _root_call(node: ast.Call, parents: dict[ast.AST, ast.AST]) -> ast.Call:
    call = node
    while isinstance(member := parents.get(call), ast.Attribute) and member.value is call:
        parent = parents.get(member)
        if not isinstance(parent, ast.Call) or parent.func is not member:
            break
        call = parent
    return call


def _binding_scopes(
    module: str,
    tree: ast.Module,
    summaries: set[str],
    *, resolve_aliases: bool = True,
) -> tuple[list[ast.AST], dict[str, _Bindings]]:
    module_nodes = _scoped_nodes(tree)
    local_helpers = _imported_helpers(module, module_nodes, summaries)
    bindings = {"<module>": _Bindings(module_nodes, local_helpers, resolve_aliases=resolve_aliases)}
    for node, owner in _symbols(tree):
        if not isinstance(node, ast.ClassDef):
            bindings[owner] = _Bindings(
                [*module_nodes, *_scoped_nodes(node)],
                local_helpers, resolve_aliases=resolve_aliases,
            )
    return module_nodes, bindings


def _imported_helpers(module: str, module_nodes: list[ast.AST], summaries: set[str]) -> set[str]:
    local_helpers = {
        target.removeprefix(module + ".").rsplit(".", 1)[-1]
        for target in summaries
        if target.startswith(module + ".")
    }
    for node in module_nodes:
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        local_helpers.update(
            alias.asname or alias.name
            for alias in node.names
            if f"{node.module}.{alias.name}" in summaries
        )
    return local_helpers


# A module's summaries depend only on its tree and the helper names it can see,
# so a later fixpoint pass or another revision with the same inputs reuses them.
_SUMMARIES: dict[tuple[str, str, frozenset[str]], frozenset[str]] = {}


def _tree_digest(tree: ast.Module) -> str:
    digest: str | None = getattr(tree, "_scan_digest", None)
    if digest is None:
        digest = hashlib.blake2b(ast.dump(tree).encode(), digest_size=16).hexdigest()
        tree._scan_digest = digest  # type: ignore[attr-defined]
    return digest


def _summaries(module: str, tree: ast.Module, known: set[str]) -> set[str]:
    helpers = frozenset(_imported_helpers(module, _scoped_nodes(tree), known))
    key = (module, _tree_digest(tree), helpers)
    if key not in _SUMMARIES:
        _SUMMARIES[key] = frozenset(_module_summaries(module, tree, known))
    return set(_SUMMARIES[key])


def _module_summaries(module: str, tree: ast.Module, known: set[str]) -> set[str]:
    _, scopes = _binding_scopes(module, tree, known)
    return {
        f"{module}.{owner}"
        for node, owner in _symbols(tree)
        if owner in scopes
        and any(
            isinstance(child, ast.Return)
            and child.value is not None
            and not scopes[owner].write_only(child.value)
            and scopes[owner].graph(child.value)
            for child in _scoped_nodes(node)
        )
    }


def _scan(
    module: str, tree: ast.Module, summaries: set[str], *,
    guarded: Counter[Site] | None = None, guarded_builders: set[str] | None = None,
    imported_sql: dict[str, dict[str, str]] | None = None,
    unresolved_sql: Counter[Site] | None = None, external_uses: set[str] | None = None,
    catalogs: dict[str, _Catalog] | None = None,
) -> Counter[Site]:
    nodes = list(ast.walk(tree))
    parents = {child: node for node in nodes for child in ast.iter_child_nodes(node)}
    require_static_schema_access(module, parents)
    module_nodes, scopes = _binding_scopes(module, tree, summaries)
    symbols = dict(_symbols(tree))
    imports = function_sql_imports(module, symbols.items(), imported_sql or {})
    for binding in scopes.values():
        binding.finite_parameters |= catalog_parameters(binding.nodes, module_nodes, catalogs)
    if external_uses is not None:
        def binding_at(node: ast.AST) -> _Bindings:
            return scopes.get(symbols.get(node, _owner(node, parents, symbols)),
                              scopes["<module>"])

        for function, arg, values in local_literal_parameters(
            tree, binding_at, (imported_sql or {}).get(module, {}), external_uses,
        ):
            scopes[function].finite_parameters.setdefault(arg, values)
        for function, arg in local_typed_parameters(tree, binding_at, external_uses):
            scopes[function].typed_parameters.add(arg)
    visibility = _visibility_helpers(tree, scopes)
    visible_builders = _imported_helpers(module, module_nodes, guarded_builders or set())
    structural_builders = sql_object_builders(
        (owner, scopes[owner].returns[len(scopes["<module>"].returns):], scopes[owner].values,
         scopes[owner].constructors)
        for owner in symbols.values() if owner in scopes
    )
    sites: Counter[Site] = Counter()
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        name = _callee(node.func)
        owner = _owner(node, parents, symbols)
        binding = scopes.get(owner, scopes["<module>"])
        site = _root_call(node, parents) if name in binding.builders else node
        unresolved = False
        imported_options: tuple[str, ...] = ()
        choices = binding.iterated_statements.get(_callee(node.args[0]), ()) if (
            name in SQL_EXECUTES and node.args
        ) else ()
        if name in binding.builders:
            reads = binding.graph(site)
        elif choices:
            reads = any(map(binding.graph, choices))
        else:
            reads = bool(node.args) and _wrapped_sql_read(node, binding)
            if not reads:
                reads, unresolved, imported_options = raw_sql_boundary(
                    node, binding, imports.get(owner, (imported_sql or {}).get(module, {})),
                    structural_builders.get(owner, set()),
                    _sql, _raw_graph_read,
                )
        if reads:
            imported_text = "\n".join(imported_options)
            fingerprint = (_fingerprint(ast.Tuple(elts=[site, ast.Constant(imported_text)]))
                           if imported_text else _fingerprint(site))
            record = Site(module, owner, fingerprint)
            sites[record] += 1
            if unresolved and unresolved_sql is not None:
                unresolved_sql[record] += 1
            if guarded is not None and (
                _guards_read(site, binding, visibility)
                or _guards_bound_read(site, binding, visibility)
                or _guarded_graph_inputs(site, binding, visibility, visible_builders)
                or _executes_guarded_builder(site, binding, visibility, visible_builders)
                or (bool(imported_options) and all(
                    _SQL_REVOCATION.search(option) for option in imported_options
                    if _raw_graph_read(option)
                ))
                or (bool(choices) and all(
                    _visible_statement(choice, binding, visibility, visible_builders)
                    for choice in choices if binding.graph(choice)
                ))
            ):
                guarded[record] += 1
    return sites


def _visibility_helpers(tree: ast.Module, scopes: dict[str, _Bindings]) -> frozenset[str]:
    guards = set(SHARED_VISIBILITY_CALLS)
    functions = [(node, name) for node, name in _symbols(tree) if isinstance(
        node, (ast.FunctionDef, ast.AsyncFunctionDef),
    )]
    for _ in functions:
        before = len(guards)
        for node, name in functions:
            binding = scopes[name]
            returns = binding.returns[len(scopes["<module>"].returns):]
            if returns and all(
                _guard_clause(returned, binding, frozenset(guards)) for returned in returns
            ):
                guards.add(node.name)
        if before == len(guards):
            break
    return frozenset(guards)


def _guards_read(node: ast.Call, binding: _Bindings, helpers: frozenset[str]) -> bool:
    clauses = [
        arg
        for part in ast.walk(node)
        if isinstance(part, ast.Call)
        and _callee(part.func) in {"where", "filter", "join", "outerjoin", "join_from"}
        for arg in part.args
    ]
    return any(_guard_clause(clause, binding, helpers) for clause in clauses) or any(
        _SQL_REVOCATION.search(_sql(arg, binding.strings)) for arg in node.args
    )


def _guards_bound_read(node: ast.Call, binding: _Bindings, helpers: frozenset[str]) -> bool:
    for name, assigned in binding.values.items():
        if not any(node is value for value in assigned):
            continue
        consumers = [value for value in (*binding.returns, *(call.args[0]
                     for call in binding.executions)) if _statement_root(value) == name]
        if consumers and all(isinstance(value, ast.Call) and _guards_read(value, binding, helpers)
                             for value in consumers):
            return True
    return False


def _guard_clause(
    clause: ast.AST, binding: _Bindings, helpers: frozenset[str],
    visiting: frozenset[ast.AST] = frozenset(),
) -> bool:
    if clause in visiting:
        return False
    if applies_visibility([clause], helpers):
        return True
    if any(
        isinstance(part, ast.UnaryOp) and isinstance(part.op, ast.Invert)
        and isinstance(part.operand, ast.Call)
        and _callee(part.operand.func) == "nora_graph_revoked"
        for part in ast.walk(clause)
    ):
        return True
    for part in ast.walk(clause):
        if not isinstance(part, ast.Name):
            continue
        assigned = [value for value in binding.values.get(part.id, ())
                    if getattr(value, "end_lineno", part.lineno) < part.lineno]
        if assigned and all(
            _guard_clause(value, binding, helpers, visiting | {clause}) for value in assigned
        ):
            return True
    return False


def _wrapped_sql_read(node: ast.Call, binding: _Bindings) -> bool:
    boundary = is_text_call(node, binding) or _callee(node.func) in SQL_EXECUTES
    return wrapped_graph_sql(node, binding, boundary, _sql, _raw_graph_read) or (
        _callee(node.func) in SQL_EXECUTES and _uses_graph_builder(node.args[0], binding)
    )


def _uses_graph_builder(value: ast.AST, binding: _Bindings,
                        seen: frozenset[str] = frozenset()) -> bool:
    if binding.write_only(value):
        return False
    if isinstance(value, ast.Name) and value.id not in seen:
        return any(_uses_graph_builder(assigned, binding, seen | {value.id})
                   for assigned in binding.values.get(value.id, ()))
    if isinstance(value, ast.Call):
        root = _statement_root(value)
        if root in binding.values:
            return root not in seen and any(
                _uses_graph_builder(assigned, binding, seen | {root})
                for assigned in binding.values[root]
            )
        return root not in binding.builders and any(
            isinstance(part, ast.Call) and _callee(part.func) in binding.summaries
            for part in ast.walk(value)
        )
    return False


def _executes_guarded_builder(
    site: ast.Call, binding: _Bindings, visibility: frozenset[str],
    guarded_builders: set[str],
) -> bool:
    if _callee(site.func) not in SQL_EXECUTES or not site.args:
        return False
    return _visible_statement(site.args[0], binding, visibility, guarded_builders)


def _visible_statement(
    statement: ast.AST, binding: _Bindings, visibility: frozenset[str],
    guarded_builders: set[str],
) -> bool:
    if isinstance(statement, (ast.Tuple, ast.List)):
        return bool(statement.elts) and all(
            _visible_statement(value, binding, visibility, guarded_builders)
            for value in statement.elts
        )
    if isinstance(statement, ast.Attribute) and statement.attr in {"c", "columns"}:
        return _visible_statement(statement.value, binding, visibility, guarded_builders)
    if not isinstance(statement, (ast.Call, ast.Name)):
        return False
    root = _statement_root(statement)
    if root in guarded_builders or (
        isinstance(statement, ast.Call) and (
            _guards_read(statement, binding, visibility)
            or _guarded_graph_inputs(statement, binding, visibility, guarded_builders)
        )
    ):
        return True
    line = getattr(statement, "lineno", 0)
    assigned = [value for value in binding.values.get(root, ())
                if getattr(value, "end_lineno", line) < line]
    return bool(assigned) and all(
        _visible_statement(value, binding, visibility, guarded_builders) for value in assigned
    )


def _guarded_graph_inputs(
    statement: ast.Call, binding: _Bindings, visibility: frozenset[str],
    guarded_builders: set[str],
) -> bool:
    # A derived select cannot expose a native row its input already denied.
    # Every referenced graph source must be proven before it can inherit that guard.
    if _statement_root(statement) not in binding.builders:
        return False
    sources = [part for part in ast.walk(statement)
               if isinstance(part, (ast.Name, ast.Attribute)) and _callee(part) in binding.tables]
    return bool(sources) and all(
        isinstance(source, ast.Name)
        and _visible_statement(source, binding, visibility, guarded_builders)
        for source in sources
    )


def _guarded_builders(module: str, tree: ast.Module, readers: set[str]) -> set[str]:
    _, scopes = _binding_scopes(module, tree, readers)
    visibility = _visibility_helpers(tree, scopes)
    candidates = {}
    for node, name in _symbols(tree):
        if f"{module}.{name}" not in readers or name not in scopes:
            continue
        results = [child.value for child in _scoped_nodes(node)
                   if isinstance(child, ast.Return) and child.value is not None]
        if results:
            candidates[name] = results
    guarded: set[str] = set()
    qualified: set[str] = set()
    while candidates:
        added = {
            name for name, results in candidates.items()
            if all(
                _visible_statement(value, scopes[name], visibility, guarded)
                for value in results
            )
        }
        if not added:
            break
        qualified.update(added)
        guarded.update(name.rsplit(".", 1)[-1] for name in added)
        for name in added:
            del candidates[name]
    return {f"{module}.{name}" for name in qualified}


def _statement_root(value: ast.AST) -> str:
    while isinstance(value, ast.Call):
        method = value.func
        if isinstance(method, ast.Attribute) and isinstance(method.value, (ast.Call, ast.Name)):
            if method.attr in _MUTATIONS | _GRAPH_SELECT:
                return method.attr
            if isinstance(method.value, ast.Name) and method.value.id in {"self", "cls"}:
                return method.attr
            value = method.value
        else:
            return _callee(method)
    return _callee(value)


def _statement_dependencies(
    site: Site, load: Callable[[str], str | None], *, resolve_aliases: bool = True,
) -> tuple[frozenset[str], frozenset[str]]:
    """Resolve table and column dependencies through aliases and query builders."""
    visited: set[tuple[str, str, int]] = set()
    tables: set[str] = set()
    columns: set[str] = set()

    @cache
    def bindings(module: str):
        tree = ast.parse(load(module) or "")
        nodes, scopes = _binding_scopes(module, tree, set(), resolve_aliases=resolve_aliases)
        symbols = {name: node for node, name in _symbols(tree)}
        imports = {alias.asname or alias.name: (node.module, alias.name)
                   for node in nodes if isinstance(node, ast.ImportFrom) and node.module
                   for alias in node.names}
        return symbols, scopes, imports, tree

    def visit(module: str, owner: str, node: ast.AST, binding: _Bindings) -> None:
        visit_key = (module, owner, id(node))
        if visit_key in visited:
            return
        visited.add(visit_key)
        sql = _sql(node, binding.strings)
        sql_tables = {match.group(1).lower() for match in SQL_TARGET.finditer(sql)}
        if sql_tables:
            tables.update(sql_tables)
            columns.add("<raw SQL>")
        symbols, _, imports, _ = bindings(module)
        if isinstance(node, ast.Name):
            _, source_name = imports.get(node.id, (None, node.id))
            if source_name in _SQL_TABLE_NAMES:
                tables.add(_SQL_TABLE_NAMES[source_name])
            elif node.id in binding.table_parameters:
                tables.add(f"<table argument {node.id}>")
            for assignment in binding.values.get(node.id, ()):
                visit(module, owner, assignment, binding)
        if isinstance(node, ast.Attribute) and node.attr in _SQL_TABLE_NAMES:
            tables.add(_SQL_TABLE_NAMES[node.attr])
        if isinstance(node, (ast.Attribute, ast.Subscript)) and (
            is_column_collection(node.value, binding.values) if resolve_aliases
            else _callee(node.value) in {"c", "columns"}
        ):
            key = ast.Constant(node.attr) if isinstance(node, ast.Attribute) else node.slice
            columns.add(key.value if isinstance(key, ast.Constant) and isinstance(key.value, str)
                        else "<dynamic column>")
        if isinstance(node, ast.Subscript) and _callee(node.value) == "tables":
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                tables.add(node.slice.value)
            else:
                tables.add("__dynamic_graph_table__")
        if isinstance(node, ast.Call):
            name = _callee(node.func)
            if name in binding.builders and any(isinstance(arg, (ast.Name, ast.Starred))
                                                for arg in node.args):
                columns.add("<unresolved projection>")
            if name in {"literal_column", "column", "text"}:
                columns.add("<raw projection>")
            target = name if name in symbols else f"{owner.rpartition('.')[0]}.{name}"
            if target in symbols:
                follow(module, target, symbols[target])
            if name in imports:
                origin, target = imports[name]
                if origin.startswith(("nora.", "evals.")) and target not in SHARED_VISIBILITY_CALLS:
                    imported = bindings(origin)[0].get(target)
                    if imported is not None:
                        follow(origin, target, imported)
        for child in ast.iter_child_nodes(node):
            visit(module, owner, child, binding)

    def follow(module: str, owner: str, node: ast.AST) -> None:
        _, scopes, _, _ = bindings(module)
        binding = scopes.get(owner, scopes["<module>"])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for part in _scoped_nodes(node):
                if isinstance(part, ast.Return) and part.value is not None:
                    visit(module, owner, part.value, binding)

    symbols, scopes, _, tree = bindings(site.module)
    owner = tree if site.symbol == "<module>" else symbols.get(site.symbol)
    assert owner is not None, site
    binding = scopes.get(site.symbol, scopes["<module>"])
    parents = {child: part for part in ast.walk(tree) for child in ast.iter_child_nodes(part)}
    local_symbols = {node: name for name, node in symbols.items()}
    def binding_at(part: ast.AST) -> _Bindings:
        return scopes.get(local_symbols.get(part, _owner(part, parents, local_symbols)),
                          scopes["<module>"])
    for node in _scoped_nodes(owner):
        if not isinstance(node, ast.Call):
            continue
        if _fingerprint(node) == site.fingerprint:
            visit(site.module, site.symbol, node, binding)
            if node.args:
                for choice in binding.iterated_statements.get(_callee(node.args[0]), ()):
                    visit(site.module, site.symbol, choice, binding)
        elif (_callee(node.func) in SQL_EXECUTES or is_text_call(node, binding)) and (
            argument := sql_argument(node)
        ) is not None:
            imports = function_import_references(site.module, _symbols(tree)).get(site.symbol)
            sql = resolve_literal_use(argument, site.module, load, _literal_statement, imports)
            text_calls = binding.text_builders | {
                name + ".text" for name in binding.sqlalchemy_imports
            }
            options = finite_sql_text(argument, binding.values | binding.finite_parameters,
                                      binding.strings, text_calls)
            if not options and site.symbol in symbols:
                for name, param, values in local_literal_parameters(
                    tree, binding_at, {}, set(),
                ):
                    if name == site.symbol and param == _callee(argument):
                        options = frozenset(value.value for value in values)
            for text in (sql, "\n".join(sorted(options))):
                folded = _fingerprint(ast.Tuple(elts=[node, ast.Constant(text)]))
                if text and folded == site.fingerprint:
                    visit(site.module, site.symbol, ast.Constant(text), binding)
    return frozenset(tables), frozenset(columns)


def _scan_modules(
    modules: dict[str, ast.Module], *, guarded: Counter[Site] | None = None,
    unresolved_sql: Counter[Site] | None = None,
) -> Counter[Site]:
    selected = {module: tree for module, tree in modules.items()
                if not module.startswith("nora.infra.sql.migrations.")}
    summaries: set[str] = set()
    for _ in range(4):
        previous = len(summaries)
        for module, tree in selected.items():
            summaries.update(_summaries(module, tree, summaries))
        if len(summaries) == previous:
            break
    sites: Counter[Site] = Counter()
    builders = (set().union(*(_guarded_builders(m, t, summaries) for m, t in selected.items()))
                if guarded is not None else set())
    external_uses: dict[str, set[str]] = {}
    imported_sql = imported_sql_bindings(modules, _literal_statement, external_uses=external_uses)
    catalogs = imported_catalogs(modules, external_uses)
    for module, tree in selected.items():
        sites.update(_scan(
            module, tree, summaries, guarded=guarded, guarded_builders=builders,
            imported_sql=imported_sql, unresolved_sql=unresolved_sql,
            external_uses=external_uses.get(module, set()), catalogs=catalogs[module],
        ))
    return sites


def _literal_statement(node: ast.AST, strings: dict[str, str]) -> str:
    if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
        return str(node.value)
    if isinstance(node, ast.Call) and _callee(node.func) == "text" and node.args:
        return _sql(node.args[0], strings)
    return _sql(node, strings)
