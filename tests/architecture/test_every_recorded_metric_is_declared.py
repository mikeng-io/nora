"""Each declared Nora instrument has a compatible producer."""
from __future__ import annotations

import ast
import importlib.util
from collections import defaultdict

from tests.unit.obs.test_metric_names import declared_instruments, production_modules


def _bindings(module: str, tree: ast.Module, by_module):
    local = {variable: (module, variable) for variable in by_module[module]}
    namespaces = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.asname is not None:
                    namespaces[name.asname] = name.name
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                package = module.rsplit(".", 1)[0]
                source = importlib.util.resolve_name("." * node.level + source, package)
            for name in node.names:
                alias = name.asname or name.name
                if name.name in by_module[source]:
                    local[alias] = source, name.name
                else:
                    namespaces[alias] = f"{source}.{name.name}"
    return local, namespaces


def test_every_recorded_metric_is_declared():
    declared = {}
    by_module = defaultdict(set)
    for module, variable, name, method in declared_instruments():
        if method is not None:
            key = module, variable
            assert key not in declared, key
            declared[key] = name, method
            by_module[module].add(variable)

    called = set()
    for module, tree in production_modules():
        local, namespaces = _bindings(module, tree, by_module)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            instrument = node.func.value
            key = None
            if isinstance(instrument, ast.Name):
                key = local.get(instrument.id)
            elif isinstance(instrument, ast.Attribute) and isinstance(instrument.value, ast.Name):
                origin = namespaces.get(instrument.value.id)
                if origin is not None and instrument.attr in by_module[origin]:
                    key = origin, instrument.attr
            if key in declared:
                name, method = declared[key]
                assert node.func.attr == method, (module, node.lineno, name)
                called.add(key)

        # DirectoryWatcher takes the two corpus-specific Counter instruments.
        for node in ast.walk(tree):
            if not isinstance(node, ast.keyword) or node.arg != "failure_counter":
                continue
            assert isinstance(node.value, ast.Name) and node.value.id in local
            key = local[node.value.id]
            assert declared[key][1] == "add", (module, node.lineno)
            called.add(key)

    assert len(called) >= 100
    unused = declared.keys() - called
    assert not unused, sorted(declared[key][0] for key in unused)
