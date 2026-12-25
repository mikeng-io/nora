"""Attribute static test dependencies to the files pytest can run."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable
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


def docstring_ids(nodes: list[ast.AST]) -> set[int]:
    ids: set[int] = set()
    for node in nodes:
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def hook_literal_ids(tree: ast.Module, path: str) -> set[int]:
    # The declaration describes graph edges. It is not a read of the modules.
    return {id(node) for node in ast.walk(_hook_value(tree))} if path == _HOOK_FILE else set()


def _loaded_modules(nodes: Iterable[ast.AST], calls: set[str]) -> set[str]:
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
        if name is not None:
            modules.add(name)
    return modules


def _dynamic_import_names(nodes: Iterable[ast.AST]) -> set[str]:
    names = {"importlib.import_module"}
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update(f"{a.asname}.import_module" for a in node.names
                         if a.name == "importlib" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib" and not node.level:
            names.update(a.asname or a.name for a in node.names if a.name == "import_module")
    return names


def loaded_by_name(nodes: list[ast.AST]) -> frozenset[str]:
    """The modules a file loads with a literal `import_module` call."""
    return frozenset(_loaded_modules(nodes, _dynamic_import_names(nodes)))


def keeps_tree(path: str) -> bool:
    """Whether `TestDependencies` reads this file's fixtures or its hook declaration."""
    return _is_conftest(path) or path == _HOOK_FILE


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


def _conftest_imports(
    tree: ast.Module, path: str, watched: set[str],
) -> tuple[set[str], dict[str, set[str]]]:
    definitions = list(_fixture_definitions(tree))
    bodies = [stmt for fn, _ in definitions for stmt in fn.body]
    outside = list(_walk([tree], skip=bodies))
    bindings: dict[str, set[str]] = defaultdict(set)
    for node in outside:
        for name, modules in _import_bindings(node, path):
            bindings[name].update(modules)
    outside_names = {node.id for node in outside if isinstance(node, ast.Name)}
    calls = _dynamic_import_names(ast.walk(tree)) if watched else set()
    exports = {}
    fixture_names: set[str] = set()
    for fn, _ in definitions:
        body = list(_walk(fn.body))
        names = {node.id for node in body if isinstance(node, ast.Name)}
        fixture_names.update(names)
        dependencies = imported_names(body, path) | {
            module for name in names for module in bindings.get(name, ())
        }
        exports[f"{module_name(path)}.{fn.name}"] = dependencies | (
            _loaded_modules(body, calls) & watched
        )
    # Imports used outside the fixture bodies, or retained for side effects,
    # can change collection for the entire conftest directory.
    modules = {
        module for name, imports in bindings.items()
        if name in outside_names or name not in fixture_names
        for module in imports
    }
    return modules | (_loaded_modules(outside, calls) & watched), exports


class TestDependencies:
    """Link static imports and conftest readers to their collectible consumers."""

    def __init__(
        self, trees: dict[str, ast.Module], imports: dict[str, frozenset[str]],
        loads: dict[str, frozenset[str]],
        graph: dict[str, set[str]] | None = None,
    ) -> None:
        self.tests = {path for path in imports if collectible(path)}
        self.conftest_tests = {
            path: {test for test in self.tests
                   if PurePosixPath(test).is_relative_to(PurePosixPath(path).parent)}
            for path in imports if _is_conftest(path)
        }
        self.test_modules = {module_name(path): path for path in self.tests}
        self.conftest_modules = {
            module_name(path): tests for path, tests in self.conftest_tests.items()
        }
        hooks = declared_hooks(trees[_HOOK_FILE]) if _HOOK_FILE in trees else {}
        watched = set(hooks)
        outgoing = dict(graph or {})
        exports: dict[str, set[str]] = {}
        for path in self.conftest_tests:
            outside, explicit = _conftest_imports(trees[path], path, watched)
            outgoing[module_name(path)] = outside
            exports.update(explicit)
        for path, names in imports.items():
            if path in self.conftest_tests:
                continue
            module = module_name(path)
            dynamic = loads[path] & watched
            outgoing[module] = outgoing.get(module, set(names)) | (names & exports.keys()) | dynamic
        for module, loaded in hooks.items():
            outgoing[module] = outgoing.get(module, set()) | loaded
        self.importers: dict[str, set[str]] = defaultdict(set)
        for module, dependencies in (outgoing | exports).items():
            parents = {
                module[:idx] for idx, char in enumerate(module)
                if char == "." and module[:idx] in outgoing
            }
            for dep in dependencies | parents:
                self.importers[dep].add(module)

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
            tests.update(self.conftest_modules.get(current, ()))
        return tests

    def readers_of(self, path: str) -> set[str]:
        if path in self.conftest_tests:
            return self.conftest_tests[path]
        return self.tests_reaching(module_name(path))
