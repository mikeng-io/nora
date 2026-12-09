"""Shared test isolation must leave unrelated tests' import closures narrow."""

import ast
from collections.abc import Iterable
from pathlib import Path

from scripts.affected_fixtures import _fixture_definitions, _walk, imported_names

ROOT = Path(__file__).resolve().parents[2]
CONFTEST = "tests/conftest.py"
HOOK_FILE = "tests/isolation_hooks.py"


def _parse(path: str) -> ast.Module:
    return ast.parse((ROOT / path).read_text(encoding="utf-8"), filename=path)


def _wide_imports(nodes: Iterable[ast.AST], path: str) -> set[str]:
    return {name for name in imported_names(nodes, path) if name.split(".")[0] in {"nora", "evals"}}


def _module_level(tree: ast.Module) -> Iterable[ast.AST]:
    return _walk([tree], skip=[
        stmt for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for stmt in (node.body if isinstance(node.body, list) else [node.body])
    ])


def _dynamic_calls(nodes: Iterable[ast.AST], tree: ast.Module) -> list[int]:
    names = {"__import__", "import_module"}
    names.update(
        alias.asname or alias.name for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in {"importlib", "builtins"}
        for alias in node.names if alias.name in names
    )
    return [
        node.lineno for node in nodes if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id in names)
            or (isinstance(node.func, ast.Attribute) and node.func.attr in names)
        )
    ]


def test_root_conftest_module_imports_are_narrow():
    conftest = _parse(CONFTEST)
    nodes = list(_module_level(conftest))
    assert not _wide_imports(nodes, CONFTEST)
    assert not _dynamic_calls(nodes, conftest)
    for helper in sorted(imported_names(nodes, CONFTEST)):
        if not helper.startswith("tests."):
            continue
        relative = helper.replace(".", "/")
        for path in (f"{relative}.py", f"{relative}/__init__.py"):
            if (ROOT / path).is_file():
                assert not _wide_imports(_module_level(_parse(path)), path), path


def test_root_autouse_fixtures_do_not_import_production_code():
    conftest = _parse(CONFTEST)
    for fixture, marker in _fixture_definitions(conftest):
        if not isinstance(marker, ast.Call) or not any(
            option.arg == "autouse"
            and not (isinstance(option.value, ast.Constant) and option.value.value is False)
            for option in marker.keywords
        ):
            continue
        nodes = list(_walk(fixture.body))
        assert not _wide_imports(nodes, CONFTEST), fixture.name
        assert not _dynamic_calls(nodes, conftest), fixture.name


def test_isolation_hooks_load_dependencies_only_from_the_literal_map():
    from scripts.affected_fixtures import declared_hooks

    hooks = _parse(HOOK_FILE)
    loader, = [node for node in hooks.body
               if isinstance(node, ast.FunctionDef) and node.name == "load_template_inputs"]
    assert declared_hooks(hooks)
    assert not _wide_imports(ast.walk(hooks), HOOK_FILE)
    assert not _dynamic_calls(_walk([hooks], skip=loader.body), hooks)
