"""Recover the finite keys of SQL loops over first-party table catalogs."""

import ast
from collections import Counter, defaultdict

from tests.architecture.graph_sql_literal_bindings import _import_references, dotted_name

_Row = tuple[str, ...]
_Catalog = _Row | dict[str, _Row | None]


def catalog_parameters(
    nodes: list[ast.AST], module_nodes: list[ast.AST], catalogs: dict[str, _Catalog] | None,
):
    """Bind an intact catalog iteration's table and column variables."""
    if not catalogs:
        return {}
    variables: dict[str, set[str]] = defaultdict(set)
    stores = Counter(node.id for node in nodes if isinstance(node, ast.Name)
                     and isinstance(node.ctx, ast.Store))
    locals_ = nodes[len(module_nodes):]
    shadowed = {node.arg for node in locals_ if isinstance(node, ast.arg)} | {
        node.id for node in locals_
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }
    for loop in nodes:
        if not isinstance(loop, ast.For) or not isinstance(loop.iter, ast.Call):
            continue
        call = loop.iter
        name = dotted_name(call.func)
        if not name.endswith(".items") or call.args or call.keywords:
            continue
        reference = name.removesuffix(".items")
        if reference.partition(".")[0] in shadowed:
            continue
        catalog = catalogs.get(reference)
        if not isinstance(catalog, dict) or any(value is None for value in catalog.values()):
            continue
        for key, value in catalog.items():
            for variable, choice in _unpack(loop.target, (key, value)):
                if stores[variable] == 1:
                    variables[variable].add(choice)
    return {name: [ast.Constant(value) for value in sorted(values)]
            for name, values in variables.items()}


def _unpack(target: ast.AST, value):
    if isinstance(target, ast.Name) and isinstance(value, str):
        yield target.id, value
    elif (isinstance(target, ast.Tuple) and isinstance(value, tuple)
          and len(target.elts) == len(value)):
        for name, actual in zip(target.elts, value, strict=True):
            yield from _unpack(name, actual)


def imported_catalogs(modules: dict[str, ast.Module], external: dict[str, set[str]]):
    references = {name: _import_references(name, tree) for name, tree in modules.items()}
    escaped: dict[str, set[str]] = defaultdict(set)
    for name, imports in references.items():
        for origin, symbol in imports.values():
            if origin != name:
                escaped[origin].add(symbol)
    inputs = {name: _declarations(tree, references[name], external.get(name, set()) | escaped[name])
              for name, tree in modules.items()}
    bound: dict[str, dict[str, _Catalog]] = {name: {} for name in modules}
    for _ in range(12):
        changed = False
        for module, (assignments, references, proxies) in inputs.items():
            catalog = bound[module]
            for name, (origin, exported) in references.items():
                source = bound.get(origin, bound.get(f"{origin}.__init__", {}))
                if name not in catalog and exported in source:
                    catalog[name] = source[exported]
                    changed = True
            for name, expression in assignments.items():
                if name not in catalog and (values := _catalog(expression, catalog, proxies)):
                    catalog[name] = values
                    changed = True
        if not changed:
            break
    return bound


def _declarations(tree: ast.Module, references: dict[str, tuple[str, str]], external: set[str]):
    assignments = [(target.id, value) for node in tree.body
                   if isinstance(node, (ast.Assign, ast.AnnAssign))
                   and (value := node.value) is not None
                   for target in (node.targets if isinstance(node, ast.Assign) else (node.target,))
                   if isinstance(target, ast.Name)]
    counts = Counter(name for name, _ in assignments)
    proxies = {alias.asname or alias.name for node in tree.body
               if isinstance(node, ast.ImportFrom) and node.module == "types"
               for alias in node.names if alias.name == "MappingProxyType"}
    rebound = set(counts) | {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    rebound.update(alias.asname or alias.name.partition(".")[0] for node in tree.body
                   if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names
                   if (alias.asname or alias.name) not in proxies
                   or getattr(node, "module", None) != "types")
    constructors = proxies - rebound
    if "dict" not in rebound:
        constructors.add("dict.fromkeys")
    mutable = _private_iteration_names(tree, external)
    return (
        {name: value for name, value in assignments if counts[name] == 1 and (
            isinstance(value, ast.Tuple) or dotted_name(getattr(value, "func", value)) in proxies
            or (name in mutable and isinstance(value, ast.Dict))
        )},
        {name: target for name, target in references.items()
         if name.partition(".")[0] not in counts}, constructors,
    )


def _private_iteration_names(tree: ast.Module, external: set[str]) -> set[str]:
    if "*" in external:
        return set()
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    eligible, escaped = set(), set(external)
    for node, parent in parents.items():
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                and node.id.startswith("_")):
            continue
        owner = parents.get(parent)
        if (isinstance(parent, ast.Attribute) and parent.attr == "items"
                and isinstance(owner, ast.Call) and owner.func is parent
                and not owner.args and not owner.keywords
                and isinstance(loop := parents.get(owner), ast.For) and loop.iter is owner):
            eligible.add(node.id)
        else:
            escaped.add(node.id)
    return eligible - escaped


def _literal_tuple(node: ast.AST, values: dict[str, _Catalog]) -> _Row | None:
    if isinstance(node, ast.Tuple) and all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.elts
    ):
        return tuple(item.value for item in node.elts)
    source = values.get(dotted_name(node))
    return source if isinstance(source, tuple) else None


def _catalog(node: ast.AST, values: dict[str, _Catalog], proxies: set[str]) -> _Catalog | None:
    if isinstance(node, ast.Name):
        return values.get(node.id)
    if isinstance(node, ast.Tuple):
        return _literal_tuple(node, values)
    if isinstance(node, ast.Call) and not node.keywords:
        name = dotted_name(node.func)
        if name in proxies and name != "dict.fromkeys" and len(node.args) == 1:
            return _catalog(node.args[0], values, proxies)
        if name == "dict.fromkeys" and name in proxies and len(node.args) == 2:
            members = _catalog(node.args[0], values, proxies)
            if members is not None:
                return dict.fromkeys(members, _literal_tuple(node.args[1], values))
    if isinstance(node, ast.Dict):
        result: dict[str, _Row | None] = {}
        for key, expression in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                result[key.value] = _literal_tuple(expression, values)
            elif (key is None
                  and isinstance(expanded := _catalog(expression, values, proxies), dict)):
                result.update(expanded)
            else:
                return None
        return result
    if isinstance(node, ast.DictComp) and len(node.generators) == 1:
        loop = node.generators[0]
        names = _literal_tuple(loop.iter, values)
        if (names and not loop.ifs and not loop.is_async and isinstance(node.key, ast.Name)
                and node.key.id == dotted_name(loop.target) and isinstance(node.value, ast.Tuple)):
            return {name: _literal_tuple(ast.Tuple(elts=[
                ast.Constant(name) if dotted_name(item) == node.key.id else item
                for item in node.value.elts
            ]), values) for name in names}
    return None
