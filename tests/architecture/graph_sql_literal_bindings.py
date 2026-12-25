"""Resolve imported SQL text and identify unresolved execution arguments."""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Callable, Iterable
from functools import cache, wraps
from importlib.util import resolve_name
from itertools import product
from math import prod
from typing import Protocol, TypeVar

_T = TypeVar("_T")
_SQL_OBJECT_BUILDERS = frozenset({
    "select", "exists", "insert", "update", "delete", "union", "union_all", "values",
})
SQL_EXECUTES = {"execute", "scalar", "scalars", "stream", "stream_scalars", "exec_driver_sql"}
SQL_TARGET = re.compile(
    r"(?:\b(?:from|join|using|copy)|^\s*table)\s+(?:ONLY\s+)?"
    r"(?:(?:\w+|\"[^\"]+\")\s*\.\s*)?[\"']?\s*(\w+)", re.I,
)


def reads_graph_sql(sql: str, graph_tables: frozenset[str]) -> bool:
    if not re.search(r"\b(?:select|copy|merge)\b|^\s*table\b", sql, re.I):
        return False
    if re.match(r"\s*copy\b", sql, re.I) and not re.search(r"\b(?:select|to)\b", sql, re.I):
        return False
    targets = {match.group(1).lower() for match in SQL_TARGET.finditer(sql)}
    return bool(targets & graph_tables or "__dynamic_graph_table__" in targets)


def dotted_name(expr: ast.AST) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute) and (parent := dotted_name(expr.value)):
        return f"{parent}.{expr.attr}"
    return ""


def _read_once(read: Callable[[ast.AST], _T]) -> Callable[[ast.AST], _T]:
    """Keep a node's reading on the node; no scan edits a tree it has parsed."""
    name = f"_read_{read.__name__.strip('_')}"

    @wraps(read)
    def kept(node: ast.AST) -> _T:
        found: _T | None = getattr(node, name, None)
        if found is None:
            found = read(node)
            setattr(node, name, found)
        return found
    return kept


@_read_once
def walked(node: ast.AST) -> tuple[ast.AST, ...]:
    return tuple(ast.walk(node))


@_read_once
def parents_of(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in walked(tree) for child in ast.iter_child_nodes(node)}


def _named_symbols(node: ast.AST, prefix: str = "") -> Iterable[tuple[ast.AST, str]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            key = f"{prefix}.{child.name}" if prefix else child.name
            yield child, key
            yield from _named_symbols(child, key)
        else:
            yield from _named_symbols(child, prefix)


@_read_once
def _symbols(node: ast.AST) -> tuple[tuple[ast.AST, str], ...]:
    return tuple(_named_symbols(node))


def _owner(node: ast.AST, parents: dict[ast.AST, ast.AST], symbols: dict[ast.AST, str]) -> str:
    here = node
    while here in parents:
        here = parents[here]
        if here in symbols:
            return symbols[here]
    return "<module>"


@_read_once
def _scoped_nodes(root: ast.AST) -> tuple[ast.AST, ...]:
    nodes = [root]
    pending = list(ast.iter_child_nodes(root))
    while pending:
        child = pending.pop()
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes.append(child)
        pending.extend(ast.iter_child_nodes(child))
    return tuple(nodes)


def imported_sql_bindings(
    modules: dict[str, ast.Module], parse: Callable[[ast.AST, dict[str, str]], str],
    *, external_uses: dict[str, set[str]] | None = None,
) -> dict[str, dict[str, str]]:
    """Follow first-party module constants and aliases to a fixed point."""
    scopes: dict[str, dict[str, str]] = {module: {} for module in modules}
    references: dict[str, dict[str, tuple[str, str]]] = {}
    assignments: dict[str, list[tuple[str, ast.AST]]] = {}
    exports: dict[str, set[str]] = {}
    for module, tree in modules.items():
        references[module] = _import_references(module, tree)
        if external_uses is not None:
            _external_function_uses(module, tree, external_uses)
        assignments[module] = [
            (target.id, node.value)
            for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        ]
        counts = Counter(name for name, _ in assignments[module])
        assignments[module] = [(name, value) for name, value in assignments[module]
                               if counts[name] == 1]
        exports[module] = {name for name, _ in assignments[module]}
        exports[module].update(name for name in references[module] if "." not in name)
    for _ in range(sum(map(len, exports.values())) + 1):
        changed = False
        for module, values in scopes.items():
            additions = {
                local: scopes[origin][name]
                for local, (origin, name) in references[module].items()
                if origin in scopes and name in exports[origin] and name in scopes[origin]
                and local not in values
            }
            values.update(additions)
            for name, expr in assignments[module]:
                if name not in values and (text := parse(expr, values)):
                    additions[name] = values[name] = text
            changed |= bool(additions)
        if not changed:
            break
    return scopes


def _external_function_uses(
    module: str, tree: ast.Module, uses: dict[str, set[str]],
) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                uses.setdefault(alias.name, set()).add("*")
        elif isinstance(node, ast.ImportFrom):
            for origin, name in _import_references(
                module, ast.Module(body=[node], type_ignores=[]),
            ).values():
                uses.setdefault(origin, set()).add(name)
                uses.setdefault(f"{origin}.{name}", set()).add("*")


def local_literal_parameters(
    tree: ast.Module, binding_at: Callable[[ast.AST], SQLBindings],
    imported: dict[str, str], external: set[str],
) -> Iterable[tuple[str, str, list[ast.Constant]]]:
    """Resolve private SQL wrappers whose strings have only direct local callers."""
    for owner, calls in _closed_local_calls(tree, external):
        binding = binding_at(owner)
        wrapped = {
            part.id for node in binding.nodes if isinstance(node, ast.Call)
            and (is_text_call(node, binding) or dotted_name(node.func).rpartition(".")[2]
                 in SQL_EXECUTES)
            and (argument := sql_argument(node)) is not None
            for part in ast.walk(argument) if isinstance(part, ast.Name)
        }
        if not wrapped:
            continue
        for index, parameter in enumerate((
            *owner.args.posonlyargs, *owner.args.args, *owner.args.kwonlyargs,
        )):
            if parameter.arg not in wrapped or parameter.arg in binding.values:
                continue
            alternatives = _literal_call_values(calls, binding_at, imported,
                                                index, parameter.arg)
            if alternatives:
                yield owner.name, parameter.arg, [ast.Constant(value) for value in alternatives]


def _literal_call_values(
    calls: list[ast.Call],
    binding_at: Callable[[ast.AST], SQLBindings], imported: dict[str, str],
    index: int, parameter: str,
) -> set[str]:
    values: set[str] = set()
    for call in calls:
        if (argument := _call_argument(call, index, parameter)) is None:
            return set()
        caller = binding_at(call)
        options = finite_sql_text(argument, caller.values | caller.finite_parameters,
                                  _visible_sql_bindings(caller, imported))
        if not options:
            return set()
        values.update(options)
    return values


def _closed_local_calls(tree: ast.Module, external: set[str]):
    nodes, parents = walked(tree), parents_of(tree)
    functions = [node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    definitions = Counter(node.name for node in functions)
    for owner in functions:
        if not (owner.name.startswith("_") and owner.name not in external and "*" not in external
                and definitions[owner.name] == 1 and not owner.decorator_list):
            continue
        uses = [node for node in nodes if isinstance(node, ast.Name) and node.id == owner.name]
        if uses and all(isinstance(call := parents.get(use), ast.Call)
                        and call.func is use for use in uses):
            yield owner, [parents[use] for use in uses]


def _call_argument(call: ast.Call, index: int, parameter: str) -> ast.AST | None:
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return None
    return call.args[index] if len(call.args) > index else next(
        (keyword.value for keyword in call.keywords if keyword.arg == parameter), None,
    )


def local_typed_parameters(
    tree: ast.Module, binding_at: Callable[[ast.AST], SQLBindings], external: set[str],
) -> Iterable[tuple[str, str]]:
    """A forwarding parameter is typed only when all its callers build SQL objects."""
    for owner, calls in _closed_local_calls(tree, external):
        binding = binding_at(owner)
        forwarded = {
            argument.id for node in binding.nodes if isinstance(node, ast.Call)
            and dotted_name(node.func).rpartition(".")[2] in SQL_EXECUTES
            and isinstance(argument := sql_argument(node), ast.Name)
        }
        for index, parameter in enumerate((*owner.args.posonlyargs, *owner.args.args)):
            name = parameter.arg
            if name not in forwarded or name in binding.values:
                continue
            if all((actual := _call_argument(call, index, name)) is not None and
                   is_sql_object(actual, binding_at(call).values,
                                 binding_at(call).constructors) is True for call in calls):
                yield owner.name, name


def function_sql_imports(
    module: str, symbols: Iterable[tuple[ast.AST, str]], scopes: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Capture direct imports in each function's lexical scope."""
    return {
        owner: scopes.get(module, {}) | {
            local: scopes[source][symbol] for local, (source, symbol) in references.items()
            if symbol in scopes.get(source, {})
        }
        for owner, references in function_import_references(module, symbols).items()
        if references
    }


def function_import_references(
    module: str, symbols: Iterable[tuple[ast.AST, str]],
) -> dict[str, dict[str, tuple[str, str]]]:
    result: dict[str, dict[str, tuple[str, str]]] = {}
    for owner, name in symbols:
        if not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        inherited = result.get(name.rpartition(".")[0], {})
        imports = [node for node in owner.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        result[name] = inherited | _import_references(
            module, ast.Module(body=imports, type_ignores=[]),
        )
    return result


def _import_references(module: str, tree: ast.Module) -> dict[str, tuple[str, str]]:
    references: dict[str, tuple[str, str]] = {}
    prefixes: dict[str, str] = {}
    package = module.rpartition(".")[0]
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                source = resolve_name("." * node.level + source, package)
            for alias in node.names:
                local = alias.asname or alias.name
                references[local] = (source, alias.name)
                prefixes[local] = f"{source}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                base = alias.name.partition(".")[0]
                prefixes[alias.asname or base] = alias.name if alias.asname else base
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        local = dotted_name(node)
        root, _, tail = local.partition(".")
        if root in prefixes:
            origin, _, name = f"{prefixes[root]}.{tail}".rpartition(".")
            references[local] = (origin, name)
    return {k: v for k, v in references.items() if v[0].split(".")[0] in {"nora", "evals"}}


def is_sql_object(
    node: ast.AST, values: dict[str, list[ast.AST]], builders: set[str],
    seen: frozenset[str] = frozenset(),
) -> bool | None:
    if isinstance(node, ast.IfExp):
        return all(is_sql_object(value, values, builders, seen) is True
                   for value in (node.body, node.orelse))
    if isinstance(node, ast.Name):
        if node.id in seen:
            return None
        assigned = values.get(node.id, ())
        sources = {is_sql_object(value, values, builders, seen | {node.id}) for value in assigned}
        return True in sources and False not in sources
    if isinstance(node, ast.Call):
        name = dotted_name(node.func)
        if name in builders and ("." in name or name not in values):
            return True
        if isinstance(node.func, ast.Attribute):
            return is_sql_object(node.func.value, values, builders, seen)
    return False


def sqlalchemy_constructors(nodes: Iterable[ast.AST], tables: set[str]) -> set[str]:
    names: set[str] = set()
    relations: set[str] = set()
    assigned: dict[str, set[str]] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy":
                    names.update(f"{alias.asname or alias.name}.{name}"
                                 for name in _SQL_OBJECT_BUILDERS)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
            names.update(alias.asname or alias.name for alias in node.names
                         if alias.name in _SQL_OBJECT_BUILDERS)
            names.update(f"{alias.asname or alias.name}.insert" for alias in node.names
                         if node.module == "sqlalchemy.dialects" and alias.name == "postgresql")
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("nora.infra.sql"):
            relations.update(alias.asname or alias.name for alias in node.names
                             if alias.name in tables)
        if (isinstance(node, ast.arg) and node.annotation is not None
                and dotted_name(node.annotation).split(".")[-1] == "Table"):
            relations.add(node.arg)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, set()).add(dotted_name(node.value))
    names = {name for name in names if name.partition(".")[0] not in assigned}
    relations.difference_update(assigned)
    for _ in assigned:
        aliases = {name for name, origins in assigned.items() if origins <= relations}
        if aliases <= relations:
            break
        relations.update(aliases)
    names.update(f"{table}.{operation}" for table in relations
                 for operation in ("insert", "update", "delete"))
    return names


def sql_object_builders(
    owners: Iterable[tuple[str, list[ast.AST], dict[str, list[ast.AST]], set[str]]],
) -> dict[str, set[str]]:
    """Recognize functions whose every result is a statically built SQL object."""
    proven: set[str] = set()
    candidates = list(owners)
    for _ in candidates:
        before = len(proven)
        for name, returns, values, constructors in candidates:
            available = constructors | _in_scope_builders(name, proven)
            if returns and all(is_sql_object(node, values, available) is True for node in returns):
                proven.add(name)
        if len(proven) == before:
            break
    return {name: _in_scope_builders(name, proven) for name, *_ in candidates}


def _in_scope_builders(owner: str, proven: set[str]) -> set[str]:
    parent = owner.rpartition(".")[0]
    return {name for name in proven if "." not in name} | {
        f"{receiver}.{method}" for name in proven for prefix, _, method in [name.rpartition(".")]
        if prefix and prefix == parent for receiver in ("self", "cls")
    }


def is_column_collection(
    node: ast.AST, values: dict[str, list[ast.AST]], seen: frozenset[str] = frozenset(),
) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in {"c", "columns"}
    if isinstance(node, ast.Name) and node.id not in seen:
        origins = values.get(node.id, ())
        return bool(origins) and all(is_column_collection(value, values, seen | {node.id})
                                     for value in origins)
    return False


def resolve_literal_use(
    expression: ast.AST, module: str, load: Callable[[str], str | None],
    parse: Callable[[ast.AST, dict[str, str]], str],
    lexical_imports: dict[str, tuple[str, str]] | None = None,
) -> str:
    """Resolve only the constants needed for one folded execution fingerprint."""
    @cache
    def declarations(origin: str):
        tree = ast.parse(load(origin) or "")
        sources: dict[str, list[ast.AST]] = {}
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            for target in targets:
                if isinstance(target, ast.Name):
                    sources.setdefault(target.id, []).append(node.value)
        return sources, _import_references(origin, tree)

    def binding(name: str, origin: str, seen: frozenset[tuple[str, str]]) -> str:
        if (origin, name) in seen:
            return ""
        visited = seen | {(origin, name)}
        values, references = declarations(origin)
        if origin == module and lexical_imports:
            references = references | lexical_imports
        source = values.get(name, ())
        if len(source) == 1:
            return fold(source[0], origin, visited)
        if not source and name in references:
            target, exported = references[name]
            return binding(exported, target, visited)
        return ""

    def fold(node: ast.AST, origin: str, seen: frozenset[tuple[str, str]]) -> str:
        if literal := parse(node, {}):
            return literal
        names = {dotted_name(value) for value in ast.walk(node)
                 if isinstance(value, (ast.Name, ast.Attribute))}
        return parse(node, {name: binding(name, origin, seen) for name in names if name})

    return fold(expression, module, frozenset())


def sql_argument(call: ast.Call) -> ast.AST | None:
    return call.args[0] if call.args else next(
        (item.value for item in call.keywords if item.arg in {"statement", "text"}), None,
    )


def _visible_sql_bindings(binding: SQLBindings, imported: dict[str, str]) -> dict[str, str]:
    # A parameter or assignment may shadow an import in the executing scope.
    parameters = {node.arg for node in binding.nodes if isinstance(node, ast.arg)}
    shadowed = parameters | binding.values.keys()
    return {
        name: sql for name, sql in imported.items() if name.partition(".")[0] not in shadowed
    } | binding.strings


def tuple_bindings(target: ast.Tuple, value: ast.AST) -> Iterable[tuple[str, ast.AST]]:
    variants = (value.body, value.orelse) if isinstance(value, ast.IfExp) else (value,)
    if not all(isinstance(source, ast.Tuple) and len(source.elts) == len(target.elts)
               for source in variants):
        return
    for source in variants:
        assert isinstance(source, ast.Tuple)
        for variable, expression in zip(target.elts, source.elts, strict=True):
            if isinstance(variable, ast.Name):
                yield variable.id, expression


def closed_statement_iterators(
    nodes: list[ast.AST], values: dict[str, list[ast.AST]], constructors: set[str],
) -> dict[str, tuple[ast.AST, ...]]:
    parents = {child: node for node in nodes for child in ast.iter_child_nodes(node)}
    choices: dict[str, tuple[ast.AST, ...]] = {}
    for loop in nodes:
        if not (isinstance(loop, ast.For) and isinstance(loop.target, ast.Name)
                and isinstance(loop.iter, ast.Name)):
            continue
        name = loop.iter.id
        assigned = values.get(name, ())
        if not (len(assigned) == 1 and isinstance(assigned[0], ast.List) and not assigned[0].elts):
            continue
        uses = [node for node in nodes if isinstance(node, ast.Name) and node.id == name
                and isinstance(node.ctx, ast.Load) and node is not loop.iter]
        appended: list[ast.AST] = []
        for use in uses:
            member = parents.get(use)
            call = parents.get(member) if member is not None else None
            if not (isinstance(member, ast.Attribute) and member.attr == "append"
                    and isinstance(call, ast.Call) and call.func is member
                    and len(call.args) == 1 and not call.keywords
                    and is_sql_object(call.args[0], values, constructors) is True):
                break
            appended.append(call.args[0])
        else:
            reassigned = any(isinstance(node, ast.Name) and node is not loop.target
                             and isinstance(node.ctx, ast.Store) and node.id == loop.target.id
                             for node in nodes)
            if appended and not reassigned:
                choices[loop.target.id] = tuple(appended)
    return choices


class SQLBindings(Protocol):
    nodes: list[ast.AST]
    text_builders: set[str]
    sqlalchemy_imports: set[str]
    constructors: set[str]
    strings: dict[str, str]
    values: dict[str, list[ast.AST]]
    finite_parameters: dict[str, list[ast.AST]]
    typed_parameters: set[str]


def is_text_call(node: ast.Call, binding: SQLBindings) -> bool:
    if isinstance(node.func, ast.Name):
        return node.func.id in binding.text_builders
    if isinstance(node.func, ast.Attribute) and node.func.attr == "text":
        return dotted_name(node.func.value).partition(".")[0] in binding.sqlalchemy_imports
    return False


def reads_named_relation(
    node: ast.Call, binding: SQLBindings, graph_tables: frozenset[str],
) -> bool:
    if not isinstance(node.func, ast.Attribute):
        return False
    method = node.func.attr
    if (method in {"table", "Table"}
            and dotted_name(node.func.value).partition(".")[0] in binding.sqlalchemy_imports):
        name = node.args[0] if node.args else next(
            (keyword.value for keyword in node.keywords if keyword.arg == "name"), None,
        )
        return not isinstance(name, ast.Constant) or name.value in graph_tables
    if method == "select_from":
        for relation in node.args:
            if isinstance(relation, ast.Call) and is_text_call(relation, binding):
                name = sql_argument(relation)
                if not isinstance(name, ast.Constant) or reads_graph_sql(
                    f"SELECT 1 FROM {name.value}", graph_tables,  # noqa: S608 — parsed only.
                ):
                    return True
    return False


def wrapped_graph_sql(
    node: ast.Call, binding: SQLBindings, boundary: bool,
    parse: Callable[[ast.AST, dict[str, str]], str], is_graph: Callable[[str], bool],
) -> bool:
    for arg in node.args:
        sql = parse(arg, binding.strings)
        if not is_graph(sql):
            continue
        if "__dynamic_graph_table__" not in sql:
            return True
        if not boundary:
            options = finite_sql_text(arg, binding.values | binding.finite_parameters,
                                      binding.strings)
            if not options or any(map(is_graph, options)):
                return True
    return False


def raw_sql_boundary(
    node: ast.Call, binding: SQLBindings, imported: dict[str, str], structural_builders: set[str],
    parse: Callable[[ast.AST, dict[str, str]], str], is_graph: Callable[[str], bool],
) -> tuple[bool, bool, tuple[str, ...]]:
    name = node.func.attr if isinstance(node.func, ast.Attribute) else dotted_name(node.func)
    # Non-SQL stream APIs also use this method name.
    if not is_text_call(node, binding) and name not in SQL_EXECUTES - {"stream", "stream_scalars"}:
        return False, False, ()
    if isinstance(node.func, ast.Name) and _local_command(name, binding):
        return False, False, ()
    argument = sql_argument(node)
    if argument is None:
        return False, False, ()
    # Inline text is already checked at its construction site.
    if name in SQL_EXECUTES and isinstance(argument, ast.Call) and is_text_call(argument, binding):
        return False, False, ()
    shared = _visible_sql_bindings(binding, imported)
    text_calls = binding.text_builders | {name + ".text" for name in binding.sqlalchemy_imports}
    sql = parse(argument, {key: value for key, value in shared.items()
                           if len(binding.values.get(key, ())) <= 1})
    if (not sql or "__dynamic_graph_table__" in sql) and (
        options := finite_sql_text(argument, binding.values | binding.finite_parameters,
                                   shared, text_calls)
    ):
        reads = [option for option in options if is_graph(option)]
        unresolved = any("__dynamic_graph_table__" in option for option in reads)
        local_graph = is_graph(parse(argument, binding.strings))
        return bool(reads), unresolved, () if unresolved or local_graph else tuple(sorted(options))
    if sql:
        dynamic = "__dynamic_graph_table__" in sql
        if is_graph(sql):
            folded = (sql,) if not dynamic and not parse(argument, binding.strings) else ()
            return True, dynamic, folded
        return dynamic, dynamic, ()
    if name in SQL_EXECUTES and is_sql_object(
        argument, binding.values, binding.constructors | structural_builders,
    ) is True:
        return False, False, ()
    if (name in SQL_EXECUTES and isinstance(argument, ast.Name)
            and argument.id in binding.typed_parameters):
        return False, False, ()
    return not isinstance(argument, ast.Constant), not isinstance(argument, ast.Constant), ()


def _local_command(name: str, binding: SQLBindings) -> bool:
    if name in binding.values:
        return False
    for tree in binding.nodes:
        if not isinstance(tree, ast.Module):
            continue
        for owner in tree.body:
            if (isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)) and owner.name == name
                    and owner.args.args and owner.args.args[0].annotation is not None):
                return dotted_name(owner.args.args[0].annotation) in {"argparse.Namespace", "dict"}
    return False


def guarded_sql_parameters(nodes: Iterable[ast.AST]) -> dict[str, list[ast.AST]]:
    """Use finite argument domains enforced at the SQL helper's entry."""
    finite: dict[str, list[ast.AST]] = {}
    function_types = (ast.FunctionDef, ast.AsyncFunctionDef)
    owner = next((node for node in nodes if isinstance(node, function_types)), None)
    if owner is None:
        return finite
    args = owner.args
    arguments = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    for check in owner.body:
        if isinstance(check, ast.Expr) and isinstance(check.value, ast.Constant):
            continue
        if not (isinstance(check, ast.If) and len(check.body) == 1 and not check.orelse
                and isinstance(check.body[0], ast.Raise) and isinstance(check.test, ast.Compare)
                and len(check.test.ops) == 1 and isinstance(check.test.ops[0], ast.NotIn)
                and isinstance(check.test.left, ast.Name) and check.test.left.id in arguments):
            break
        domain = check.test.comparators[0]
        if not isinstance(domain, (ast.Tuple, ast.List, ast.Set)) or not all(
            isinstance(value, ast.Constant) and isinstance(value.value, str)
            for value in domain.elts
        ):
            break
        name = check.test.left.id
        if any(isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store) and part.id == name
               for part in ast.walk(owner)):
            break
        finite[name] = domain.elts
    return finite


def finite_sql_text(
    expression: ast.AST, values: dict[str, list[ast.AST]], imported: dict[str, str],
    text_calls: set[str] | None = None,
) -> frozenset[str]:
    """Fold exact SQL alternatives. An unproved fragment invalidates the whole statement."""
    return _FiniteSQL(values, imported, text_calls or set()).strings(expression, {})


class _FiniteSQL:
    def __init__(self, values: dict[str, list[ast.AST]], imported: dict[str, str],
                 text_calls: set[str]) -> None:
        self.values = values
        self.imported = imported
        self.text_calls = text_calls

    def strings(self, expr: ast.AST, bindings: dict[str, str]) -> frozenset[str]:
        if isinstance(expr, ast.Constant) and type(expr.value) in {str, int, float}:
            return frozenset({str(expr.value)})
        if isinstance(expr, (ast.Name, ast.Attribute)) and (name := dotted_name(expr)):
            if name in bindings:
                return frozenset({bindings[name]})
            if name in self.values:
                active = _ACTIVE_NAME + name
                return (frozenset() if active in bindings else
                        self._all(self.values[name], bindings | {active: ""}))
            if name in self.imported and "__dynamic_graph_table__" not in self.imported[name]:
                return frozenset({self.imported[name]})
        if isinstance(expr, ast.JoinedStr):
            return self._combine(expr.values, bindings, "")
        if (isinstance(expr, ast.FormattedValue) and expr.format_spec is None
                and expr.conversion == -1):
            return self.strings(expr.value, bindings)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return self._combine((expr.left, expr.right), bindings, "")
        if isinstance(expr, ast.IfExp):
            return self._all((expr.body, expr.orelse), bindings)
        if isinstance(expr, ast.Call):
            return self._call(expr, bindings)
        return frozenset()

    def _all(self, expressions: Iterable[ast.AST], bindings: dict[str, str]) -> frozenset[str]:
        options = [self.strings(expr, bindings) for expr in expressions]
        if not options or not all(options):
            return frozenset()
        return frozenset().union(*options)

    def _combine(self, expressions: Iterable[ast.AST], bindings: dict[str, str],
                 separator: str) -> frozenset[str]:
        return _combine_sql_parts((self.strings(expr, bindings) for expr in expressions), separator)

    def _call(self, expr: ast.Call, bindings: dict[str, str]) -> frozenset[str]:
        name = dotted_name(expr.func)
        if (name in self.text_calls and name.partition(".")[0] not in self.values
                and (argument := sql_argument(expr)) is not None):
            return self.strings(argument, bindings)
        if (isinstance(expr.func, ast.Name) and expr.func.id == "int"
                and "int" not in self.values and len(expr.args) == 1 and not expr.keywords):
            # An integer conversion cannot introduce SQL tokens.
            return frozenset({"0"})
        if len(expr.args) == 1 and not expr.keywords and self._quotes_identifier(expr.func):
            identifiers = self.strings(expr.args[0], bindings) or {"__dynamic_graph_table__"}
            return frozenset('"' + value.replace('"', '""') + '"' for value in identifiers)
        if (isinstance(expr.func, ast.Attribute) and expr.func.attr == "replace"
                and len(expr.args) == 2 and not expr.keywords):
            args = [self.strings(arg, bindings) for arg in (expr.func.value, *expr.args)]
            if prod(map(len, args)) <= 512:
                return frozenset(base.replace(old, new) for base, old, new in product(*args))
        if (isinstance(expr.func, ast.Attribute) and expr.func.attr == "join"
                and len(expr.args) == 1 and not expr.keywords):
            parts = self._sequence(expr.args[0], bindings)
            if parts is not None:
                return frozenset().union(*(
                    _combine_sql_parts(parts, sep)
                    for sep in self.strings(expr.func.value, bindings)
                ))
        return frozenset()

    def _quotes_identifier(self, expr: ast.AST) -> bool:
        origins = self.values.get(expr.id, ()) if isinstance(expr, ast.Name) else (expr,)
        return bool(origins) and all(dotted_name(value).endswith((
            ".dialect.identifier_preparer.quote", ".dialect.identifier_preparer.quote_identifier",
        )) for value in origins)

    def _sequence(self, expr: ast.AST, bindings: dict[str, str]):
        if isinstance(expr, (ast.Tuple, ast.List)):
            return [self.strings(part, bindings) for part in expr.elts]
        if isinstance(expr, ast.Name) and len(self.values.get(expr.id, ())) == 1:
            key = _ACTIVE_NAME + expr.id
            if key not in bindings:
                return self._sequence(self.values[expr.id][0], bindings | {key: ""})
        if isinstance(expr, ast.ListComp) and len(expr.generators) == 1:
            loop = expr.generators[0]
            if isinstance(loop.target, ast.Name) and not loop.ifs and not loop.is_async:
                members = self._sequence(loop.iter, bindings)
                if members is not None and all(len(member) == 1 for member in members):
                    return [self.strings(expr.elt, bindings | {loop.target.id: next(iter(member))})
                            for member in members]
        return None


_ACTIVE_NAME = "\x00"


def _combine_sql_parts(parts: Iterable[frozenset[str]], sep: str) -> frozenset[str]:
    total = 1
    variants = list(parts)
    for variant in variants:
        total *= len(variant)
        if total > 512:
            return frozenset()
    return frozenset(sep.join(choice) for choice in product(*variants))
