"""Attribute static test dependencies to the files pytest can run."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable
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


def _import_bindings(node: ast.AST, path: str) -> Iterable[tuple[str, set[str]]]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.asname or alias.name.split(".")[0], {alias.name}
    elif isinstance(node, ast.ImportFrom):
        if node.level:
            package = path.split("/")[:-node.level]
            prefix = ".".join(part for part in (*package, node.module) if part)
        else:
            prefix = node.module or ""
        for alias in node.names:
            modules = {prefix} if prefix else set()
            if alias.name != "*":
                modules.add(f"{prefix}.{alias.name}" if prefix else alias.name)
            yield alias.asname or alias.name, modules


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


def _literal_name(node: ast.AST) -> str | None:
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
        conftest_exports = {
            name: fixture.modules for name, fixture in exported.items() if fixture.from_conftest
        }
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
        self.fixtures = FixtureMap(trees, self.tests, sources, exported, helper_requests)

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
