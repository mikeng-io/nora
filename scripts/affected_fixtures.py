"""Attribute static test dependencies to the files pytest can run."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath

_HOOK_FILE = "tests/isolation_hooks.py"


def module_name(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def collectible(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") and name.endswith(".py")


def _is_conftest(path: str) -> bool:
    return path.rsplit("/", 1)[-1] == "conftest.py"


def _import_from_prefix(node: ast.ImportFrom, path: str) -> str:
    if node.level:
        package = path.split("/")[:-node.level]
        return ".".join(part for part in (*package, node.module) if part)
    return node.module or ""


def _import_bindings(node: ast.AST, path: str) -> Iterable[tuple[str, set[str]]]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.asname or alias.name.split(".")[0], {alias.name}
    elif isinstance(node, ast.ImportFrom):
        prefix = _import_from_prefix(node, path)
        for alias in node.names:
            modules = {prefix} if prefix else set()
            if alias.name != "*":
                modules.add(f"{prefix}.{alias.name}" if prefix else alias.name)
            yield alias.asname or alias.name, modules


def _imported_conftest_modules(
    tree: ast.Module, path: str, conftest_modules: set[str],
) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names if alias.name in conftest_modules)
        elif isinstance(node, ast.ImportFrom):
            prefix = _import_from_prefix(node, path)
            for alias in node.names:
                if alias.name == "*" and prefix in conftest_modules:
                    imported.add(prefix)
                elif (
                    module := f"{prefix}.{alias.name}" if prefix else alias.name
                ) in conftest_modules:
                    imported.add(module)
    return imported


def imported_names(nodes: Iterable[ast.AST], path: str) -> set[str]:
    return {name for node in nodes for _, names in _import_bindings(node, path) for name in names}


_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _walk(nodes: Iterable[ast.AST], *, skip: Iterable[ast.AST] = ()) -> Iterable[ast.AST]:
    excluded = set(skip)
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if node not in excluded:
            yield node
            stack.extend(ast.iter_child_nodes(node))


def _literal_name(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _hook_value(tree: ast.Module) -> ast.Dict:
    stores = [node for node in ast.walk(tree) if (
        isinstance(node, ast.Name) and node.id == "HOOKS"
        and isinstance(node.ctx, (ast.Store, ast.Del))
    )]
    assignments = [
        node.value for node in tree.body if (
            isinstance(node, ast.Assign) and len(stores) == 1 and stores[0] in node.targets
        ) or (
            isinstance(node, ast.AnnAssign) and len(stores) == 1 and stores[0] is node.target
        )
    ]
    if len(assignments) != 1 or not isinstance(assignments[0], ast.Dict):
        raise ValueError("isolation HOOKS must be a literal dict")
    return assignments[0]


def declared_hooks(tree: ast.Module) -> dict[str, set[str]]:
    """Read the hook graph without executing the test helper."""
    mapping = _hook_value(tree)
    hooks: dict[str, set[str]] = {}
    for key, value in zip(mapping.keys, mapping.values, strict=True):
        watched = _literal_name(key) if key is not None else None
        if watched is None or watched in hooks or not isinstance(value, ast.Tuple):
            raise ValueError("isolation HOOKS must map unique string keys to literal tuples")
        loaded = {_literal_name(item) for item in value.elts}
        if None in loaded:
            raise ValueError("isolation HOOKS dependencies must be string literals")
        hooks[watched] = {name for name in loaded if name is not None}
    return hooks


def hook_literal_ids(tree: ast.Module, path: str) -> set[int]:
    # The declaration describes graph edges. It is not a read of the modules.
    return {id(node) for node in ast.walk(_hook_value(tree))} if path == _HOOK_FILE else set()


def _hook_imports(
    nodes: Iterable[ast.AST], watched: set[str], calls: set[str],
) -> set[str]:
    modules: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name):
            call = fn.id
        elif isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            call = f"{fn.value.id}.{fn.attr}"
        else:
            continue
        if call not in calls:
            continue
        argument = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == "name"), None,
        )
        name = _literal_name(argument) if argument is not None else None
        if name is not None and name in watched:
            modules.add(name)
    return modules


def _dynamic_import_names(tree: ast.Module) -> set[str]:
    names = {"importlib.import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(f"{a.asname}.import_module" for a in node.names
                         if a.name == "importlib" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib" and not node.level:
            names.update(a.asname or a.name for a in node.names if a.name == "import_module")
    return names


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted_name(node.value)) is not None:
        return f"{base}.{node.attr}"
    return None


def _call_name(fn: ast.AST) -> str:
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute) and (base := _dotted_name(fn.value)) is not None:
        return f"{base}.{fn.attr}"
    return ""


def _literal_strings(node: ast.AST) -> set[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List)):
        values: set[str] = set()
        for item in node.elts:
            if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
                return None
            values.add(item.value)
        return values
    return None


def _module_bindings(tree: ast.Module, path: str) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                binding = alias.asname or alias.name.split(".")[0]
                bindings[binding] = alias.name if alias.asname else binding
        elif isinstance(node, ast.ImportFrom):
            prefix = _import_from_prefix(node, path)
            for alias in node.names:
                if alias.name != "*":
                    bindings[alias.asname or alias.name] = (
                        f"{prefix}.{alias.name}" if prefix else alias.name
                    )
    return bindings


def _scope_index(
    tree: ast.Module,
) -> Callable[[ast.AST], tuple[dict[str, int], dict[str, str]]]:
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }

    def enclosing(node: ast.AST) -> ast.AST:
        current = node
        while current is not tree:
            current = parents.get(current, tree)
            if isinstance(
                current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef),
            ):
                return current
        return tree

    events: dict[ast.AST, list[tuple[str, str, str | None]]] = defaultdict(list)
    for node in ast.walk(tree):
        scope = enclosing(node)
        if isinstance(node, ast.Import):
            for alias in node.names:
                binding = alias.asname or alias.name.split(".")[0]
                events[scope].append(
                    (binding, "plain-import", alias.name if alias.asname else binding),
                )
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    events[scope].append((alias.asname or alias.name, "import", None))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            events[scope].append((node.id, "store", None))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            events[scope].append((node.name, "store", None))
            arguments = [
                *node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                *(arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None),
            ]
            events[node].extend((argument.arg, "store", None) for argument in arguments)
        elif isinstance(node, ast.ClassDef):
            events[scope].append((node.name, "store", None))
        elif isinstance(node, ast.Lambda):
            arguments = [
                *node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                *(arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None),
            ]
            events[node].extend((argument.arg, "store", None) for argument in arguments)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            events[scope].append((node.name, "store", None))

    def visible(node: ast.AST) -> tuple[dict[str, int], dict[str, str]]:
        scope = enclosing(node)
        chain = [scope]
        while scope is not tree:
            scope = enclosing(scope)
            chain.append(scope)
        counts: dict[str, int] = defaultdict(int)
        plain_imports: dict[str, str] = {}
        for current in chain:
            for name, kind, module in events[current]:
                counts[name] += 1
                if kind == "plain-import" and module is not None:
                    plain_imports[name] = module
        return dict(counts), plain_imports

    return visible


def _plain_import_resolution(
    owner: ast.AST, counts: dict[str, int], plain_imports: dict[str, str],
) -> str | None:
    dotted = _dotted_name(owner)
    if dotted is None:
        return None
    root, *rest = dotted.split(".")
    if counts.get(root) != 1 or root not in plain_imports:
        return None
    return ".".join([plain_imports[root], *rest])


def _constant_loop_resolution(
    tree: ast.Module, owner: str, counts: dict[str, int], call: ast.Call,
) -> set[str] | None:
    if counts.get(owner) != 1:
        return None
    import_names = _dynamic_import_names(tree)
    constants: dict[str, set[str]] = {}
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and counts.get(statement.targets[0].id) == 1
            and (values := _literal_strings(statement.value)) is not None
        ):
            constants[statement.targets[0].id] = values
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.For) and isinstance(node.target, ast.Name)
            and isinstance(node.iter, ast.Name)
            and counts.get(node.target.id) == 1
            and node.iter.id in constants
        ):
            continue
        for statement in node.body:
            if not (
                isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == owner
                and isinstance(statement.value, ast.Call)
                and _call_name(statement.value.func) in import_names
                and len(statement.value.args) == 1
                and not statement.value.keywords
                and isinstance(statement.value.args[0], ast.Name)
                and statement.value.args[0].id == node.target.id
            ):
                continue
            if any(descendant is call for descendant in ast.walk(node)):
                return set(constants[node.iter.id])
    return None


def _pkgutil_imports(tree: ast.Module) -> tuple[set[str], set[str], bool]:
    module_aliases: set[str] = set()
    function_aliases: set[str] = set()
    star = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            module_aliases.update(
                alias.asname or "pkgutil" for alias in node.names if alias.name == "pkgutil"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "pkgutil" and not node.level:
            for alias in node.names:
                if alias.name == "*":
                    star = True
                elif alias.name in {"walk_packages", "iter_modules"}:
                    function_aliases.add(alias.asname or alias.name)
    return module_aliases, function_aliases, star


def _walked_package_names(
    tree: ast.Module, path: str,
) -> tuple[set[str], bool]:
    visible_bindings = _scope_index(tree)
    module_aliases, function_aliases, star = _pkgutil_imports(tree)
    functions = {"walk_packages", "iter_modules"}
    calls: list[ast.Call] = []
    opaque = star
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in function_aliases:
            opaque = True
            continue
        dotted = _dotted_name(node.func)
        if dotted is None:
            continue
        parts = dotted.split(".")
        if parts[-1] in functions and parts[0] in module_aliases | {"pkgutil"}:
            calls.append(node)
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name) and node.id in function_aliases
            and isinstance(node.ctx, ast.Load)
        ):
            opaque = True
        if (
            isinstance(node, ast.Name) and node.id in module_aliases
            and isinstance(node.ctx, ast.Load)
        ):
            parent = parents.get(node)
            if not (
                isinstance(parent, ast.Attribute)
                and any(parent is call.func for call in calls)
            ):
                opaque = True
        if isinstance(node, ast.Attribute) and node.attr in functions:
            dotted = _dotted_name(node)
            if (
                dotted is not None
                and dotted.split(".")[0] in module_aliases | {"pkgutil"}
                and not any(node is call.func for call in calls)
            ):
                opaque = True
    if not calls:
        return set(), opaque
    if _is_conftest(path):
        opaque = True
    packages: set[str] = set()
    for call in calls:
        counts, plain_imports = visible_bindings(call)
        root = (_dotted_name(call.func) or "").split(".", 1)[0]
        if counts.get(root) != 1 or plain_imports.get(root) != "pkgutil":
            opaque = True
            continue
        target = next(iter(call.args), None)
        if not isinstance(target, ast.Attribute) or target.attr != "__path__":
            opaque = True
            continue
        owner = target.value
        resolved = _plain_import_resolution(owner, counts, plain_imports)
        names = {resolved} if resolved is not None else None
        if names is None and isinstance(owner, ast.Name):
            names = _constant_loop_resolution(tree, owner.id, counts, call)
        if not names:
            opaque = True
        else:
            packages.update(names)
    return packages, opaque


def _validate_fixture_reexports(
    trees: dict[str, ast.Module], exported: dict[str, _Fixture],
) -> None:
    exporting = {name.rsplit(".", 1)[0] for name in exported}
    def is_conftest_module(module: str) -> bool:
        return module.rsplit(".", 1)[-1] == "conftest"

    def opaque(path: str, shape: str) -> ValueError:
        return ValueError(f"fixture {shape} re-export is not statically resolvable in {path}")

    for path, tree in trees.items():
        reexport_module = not collectible(path)
        bindings = _module_bindings(tree, path)
        fixture_bindings = {
            binding for binding, target in bindings.items() if target in exported
        }
        for node in tree.body:
            if isinstance(node, ast.Import):
                if reexport_module and any(
                    alias.name in exporting and not is_conftest_module(alias.name)
                    for alias in node.names
                ):
                    raise opaque(path, "module")
            elif isinstance(node, ast.ImportFrom):
                prefix = _import_from_prefix(node, path)
                for alias in node.names:
                    candidate = f"{prefix}.{alias.name}" if prefix else alias.name
                    if alias.name == "*":
                        if prefix in exporting and not is_conftest_module(prefix):
                            raise opaque(path, "star")
                    elif (
                        reexport_module and candidate in exporting
                        and not is_conftest_module(candidate)
                    ):
                        raise opaque(path, "module")
            elif reexport_module and isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                if isinstance(value, ast.Name) and value.id in fixture_bindings:
                    raise opaque(path, "alias")
                if isinstance(value, ast.Attribute) and (dotted := _dotted_name(value)) is not None:
                    root = dotted.split(".", 1)[0]
                    if (
                        bindings.get(root) in exporting
                        and not is_conftest_module(bindings[root])
                    ):
                        raise opaque(path, "attribute")


def _arguments(fn: _Function) -> set[str]:
    args = fn.args
    positional = [*args.posonlyargs, *args.args]
    required = positional[:len(positional) - len(args.defaults)]
    return {arg.arg for arg in required} | {
        arg.arg for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if default is None
    }


@dataclass
class _Requests:
    names: set[str] = field(default_factory=set)
    computed: bool = False

    def include(self, other: _Requests) -> None:
        self.names.update(other.names)
        self.computed |= other.computed

    def scan(self, nodes: Iterable[ast.AST]) -> None:
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            attribute = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if attribute == "usefixtures":
                for fixture_arg in node.args:
                    if (name := _literal_name(fixture_arg)) is None:
                        self.computed = True
                    else:
                        self.names.add(name)
            elif attribute == "getfixturevalue":
                arg = next(iter(node.args), None)
                if arg is None:
                    arg = next((kw.value for kw in node.keywords if kw.arg == "argname"), None)
                if arg is not None and (name := _literal_name(arg)) is not None:
                    self.names.add(name)
                else:
                    self.computed = True


@dataclass
class _Fixture:
    path: str
    binding: str
    name: str
    requests: _Requests
    modules: set[str]
    autouse: bool
    from_conftest: bool


def _fixture_marker(fn: _Function, aliases: set[str], pytest_aliases: set[str]) -> ast.expr | None:
    for decorator in fn.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name) and target.id in aliases:
            return decorator
        if (isinstance(target, ast.Attribute) and target.attr == "fixture"
                and isinstance(target.value, ast.Name) and target.value.id in pytest_aliases):
            return decorator
    return None


def _fixture_definitions(tree: ast.Module) -> Iterable[tuple[_Function, ast.expr]]:
    aliases: set[str] = set()
    pytest_aliases = {"pytest"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            pytest_aliases.update(a.asname or a.name for a in node.names if a.name == "pytest")
        elif isinstance(node, ast.ImportFrom) and node.module == "pytest" and not node.level:
            aliases.update(a.asname or a.name for a in node.names if a.name == "fixture")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            marker := _fixture_marker(node, aliases, pytest_aliases)
        ) is not None:
            yield node, marker


@dataclass
class _FixtureSource:
    fixtures: list[_Fixture]
    outside_modules: set[str]
    requests: _Requests
    hook_imports: set[str]


def _fixture_source(tree: ast.Module, path: str, watched: set[str]) -> _FixtureSource:
    definitions = list(_fixture_definitions(tree))
    bodies = [stmt for fn, _ in definitions for stmt in fn.body]
    fixture_functions = {fn for fn, _ in definitions}
    outside = list(_walk([tree], skip=bodies))
    bindings: dict[str, set[str]] = defaultdict(set)
    for node in outside:
        for name, modules in _import_bindings(node, path):
            bindings[name].update(modules)
    outside_names = {node.id for node in outside if isinstance(node, ast.Name)}
    requests = _Requests()
    requests.scan(outside)
    dynamic_import_names = _dynamic_import_names(tree) if watched else set()
    outside_hook_imports = _hook_imports(outside, watched, dynamic_import_names)
    hook_imports = set(outside_hook_imports)
    fixtures = []
    used_in_bodies: set[str] = set()
    for fn, marker in definitions:
        body = list(_walk(fn.body))
        names = {node.id for node in body if isinstance(node, ast.Name)}
        used_in_bodies.update(names)
        modules = imported_names(body, path) | {
            module for name in names for module in bindings.get(name, ())
        }
        if watched:
            fixture_hook_imports = _hook_imports(body, watched, dynamic_import_names)
            modules.update(fixture_hook_imports)
            hook_imports.update(fixture_hook_imports)
        options = (
            {option.arg: option.value for option in marker.keywords}
            if isinstance(marker, ast.Call) else {}
        )
        fixture_name = _literal_name(options["name"]) if "name" in options else None
        autouse = options.get("autouse")
        fixture_requests = _Requests(_arguments(fn))
        fixture_requests.scan(body)
        enabled = autouse is not None and not (
            isinstance(autouse, ast.Constant) and autouse.value is False
        )
        fixtures.append(_Fixture(
            path, fn.name, fixture_name or fn.name, fixture_requests, modules, enabled,
            from_conftest=_is_conftest(path),
        ))

    # An unused import (including a star import) may be there for side effects.
    outside_modules = {
        mod for name, modules in bindings.items()
        if name in outside_names or name not in used_in_bodies
        for mod in modules
    }
    outside_modules.update(outside_hook_imports)
    for node in outside:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
            and node not in fixture_functions
            and collectible(path)
        ):
            requests.names.update(_arguments(node))
    return _FixtureSource(fixtures, outside_modules, requests, hook_imports)


def _within(test: str, conftest: str) -> bool:
    return PurePosixPath(test).is_relative_to(PurePosixPath(conftest).parent)


def _fixture_closure(
    requests: _Requests, visible: list[_Fixture],
) -> tuple[set[int], bool]:
    by_name: dict[str, list[int]] = defaultdict(list)
    for idx, fixture in enumerate(visible):
        by_name[fixture.name].append(idx)
    pending = [idx for idx, fixture in enumerate(visible) if fixture.autouse]
    pending.extend(idx for name in requests.names for idx in by_name.get(name, ()))
    used: set[int] = set()
    computed = requests.computed
    while pending:
        idx = pending.pop()
        if idx in used:
            continue
        used.add(idx)
        computed |= visible[idx].requests.computed
        for name in visible[idx].requests.names:
            # Keep overlapping definitions at file granularity, including overrides
            # that request their parent fixture by the same name.
            pending.extend(by_name.get(name, ()))
    return used, computed


def _fixture_reexports(
    trees: dict[str, ast.Module], exported: dict[str, _Fixture],
) -> dict[str, _Fixture]:
    resolved = dict(exported)
    while True:
        changed = False
        for path, tree in trees.items():
            module = module_name(path)
            for node in tree.body:
                if not isinstance(node, ast.ImportFrom):
                    continue
                for binding, names in _import_bindings(node, path):
                    if binding == "*":
                        continue
                    for name in names:
                        if (fixture := resolved.get(name)) is not None:
                            key = f"{module}.{binding}"
                            if key not in resolved:
                                resolved[key] = fixture
                                changed = True
        if not changed:
            return resolved


class FixtureMap:
    """Index conftest dependencies and database consumers at test-file granularity."""

    def __init__(
        self, trees: dict[str, ast.Module], tests: set[str],
        sources: dict[str, _FixtureSource], exported: dict[str, _Fixture],
        helper_requests: dict[str, _Requests],
    ) -> None:
        scopes = {
            path: {test for test in tests if _within(test, path)}
            for path in trees if _is_conftest(path)
        }
        for path, source in sources.items():
            if (requests := helper_requests.get(module_name(path))) is not None:
                source.requests.include(requests)
            for fixture in source.fixtures:
                for dep in fixture.modules & helper_requests.keys():
                    fixture.requests.include(helper_requests[dep])
        for path in tests | scopes.keys():
            for node in trees[path].body:
                if not isinstance(node, ast.ImportFrom):
                    continue
                for binding, names in _import_bindings(node, path):
                    for name in names & exported.keys():
                        fixture = exported[name]
                        local_name = binding if fixture.name == fixture.binding else fixture.name
                        sources[path].fixtures.append(replace(fixture, path=path, name=local_name))
        self.conftest_tests = scopes
        self.outside_imports = {path: sources[path].outside_modules for path in scopes}
        self.import_users: dict[str, set[str]] = defaultdict(set)
        self.database_tests: set[str] = set()
        for path, scoped_tests in scopes.items():
            for dep in self.outside_imports[path]:
                self.import_users[dep].update(scoped_tests)
        for test in tests:
            conftests = [path for path in scopes if test in scopes[path]]
            visible = [fixture for path in (*conftests, test) for fixture in sources[path].fixtures]
            requests = _Requests()
            for path in (*conftests, test):
                requests.include(sources[path].requests)
            used, computed = _fixture_closure(requests, visible)
            for idx in used:
                self._attribute(visible[idx], {test})
            if computed:
                for fixture in visible:
                    self._attribute(fixture, scopes.get(fixture.path, {test}))
    def _attribute(self, fixture: _Fixture, tests: set[str]) -> None:
        if fixture.name == "_pg_container":
            self.database_tests.update(tests)
        if fixture.from_conftest:
            for dep in fixture.modules:
                self.import_users[dep].update(tests)


class TestDependencies:
    """Link test imports and fixture uses to their collectible consumers."""

    def __init__(
        self, trees: dict[str, ast.Module], imports: dict[str, frozenset[str]],
        graph: dict[str, set[str]] | None = None,
    ) -> None:
        self.tests = {path for path in trees if collectible(path)}
        hooks = declared_hooks(trees[_HOOK_FILE]) if _HOOK_FILE in trees else {}
        watched = set(hooks)
        sources = {path: _fixture_source(tree, path, watched) for path, tree in trees.items()}
        exported = {
            f"{module_name(path)}.{fixture.binding}": fixture
            for path, source in sources.items() for fixture in source.fixtures
        }
        exported = _fixture_reexports(trees, exported)
        _validate_fixture_reexports(trees, exported)
        conftest_module_names = {
            module_name(path) for path in trees if _is_conftest(path)
        }
        for path, tree in trees.items():
            if (
                imports.get(path, frozenset()) & conftest_module_names
                and _imported_conftest_modules(tree, path, conftest_module_names)
            ):
                raise ValueError("opaque conftest import is not statically resolvable")
        conftest_exports = {
            name: fixture.modules for name, fixture in exported.items() if fixture.from_conftest
        }
        walked: dict[str, set[str]] = {}
        pkgutil_imports = {"pkgutil", "pkgutil.walk_packages", "pkgutil.iter_modules"}
        for path, tree in trees.items():
            if not imports.get(path, frozenset()) & pkgutil_imports:
                continue
            packages, opaque = _walked_package_names(tree, path)
            if opaque:
                raise ValueError("pkgutil package walk is not statically resolvable")
            if packages:
                walked[module_name(path)] = packages
        self.test_modules = {module_name(path): path for path in self.tests}
        outgoing = dict(graph or {})
        # Explicit imports of a fixture symbol reach its body without loading
        # every fixture in that conftest into the importing test's scope.
        outgoing.update(conftest_exports)
        for path, names in imports.items():
            module = module_name(path)
            if _is_conftest(path):
                outgoing[module] = sources[path].outside_modules
            else:
                outgoing[module] = outgoing.get(module, set(names)) | (
                    names & conftest_exports.keys()
                ) | sources[path].hook_imports
        for module, loaded in hooks.items():
            outgoing[module] = outgoing.get(module, set()) | loaded
        for module, packages in walked.items():
            if graph is None:
                if any(package == "tests" or package.startswith("tests.") for package in packages):
                    raise ValueError("tests package walk requires the import graph")
                continue
            graph_modules = set(graph)
            members = {
                candidate for package in packages for candidate in graph_modules
                if candidate == package or candidate.startswith(f"{package}.")
            }
            missing = {
                package for package in packages
                if not any(
                    candidate == package or candidate.startswith(f"{package}.")
                    for candidate in graph_modules
                )
            }
            if missing:
                raise ValueError("pkgutil walked package missing from the import graph")
            outgoing[module] = outgoing.get(module, set()) | members
        self.importers: dict[str, set[str]] = defaultdict(set)
        for module, dependencies in outgoing.items():
            parents = {
                module[:idx] for idx, char in enumerate(module)
                if char == "." and module[:idx] in outgoing
            }
            for dep in dependencies | parents:
                self.importers[dep].add(module)

        helper_requests: dict[str, _Requests] = defaultdict(_Requests)
        for path, source in sources.items():
            if path in self.tests or _is_conftest(path):
                continue
            if source.requests.names or source.requests.computed:
                for importer in self._modules_reaching(module_name(path)):
                    helper_requests[importer].include(source.requests)
        self.fixtures = FixtureMap(
            trees, self.tests, sources, exported, helper_requests,
        )

    def _modules_reaching(self, module: str) -> Iterable[str]:
        seen: set[str] = set()
        pending = [module]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            pending.extend(self.importers.get(current, ()))
            yield current

    def tests_reaching(self, module: str) -> set[str]:
        tests: set[str] = set()
        for current in self._modules_reaching(module):
            if current in self.test_modules:
                tests.add(self.test_modules[current])
            tests.update(self.fixtures.import_users.get(current, ()))
        return tests

    def readers_of(self, path: str) -> set[str]:
        if path in self.fixtures.conftest_tests:
            return self.fixtures.conftest_tests[path]
        return self.tests_reaching(module_name(path))
