"""Each declared Nora instrument has a compatible producer."""
from __future__ import annotations

import ast
from collections import defaultdict

from tests.unit.obs.test_metric_names import (
    declared_instruments,
    instrument_bindings,
    instrument_key,
    production_modules,
)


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
        local, namespaces = instrument_bindings(module, tree, by_module)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            key = instrument_key(node.func.value, local, namespaces)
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
