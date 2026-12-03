"""The ambient memory sources report an unavailable measurement."""

import ast
from pathlib import Path

from nora.app.fire import STAGE_FIRE_MEMORY, STAGE_FIRE_PEOPLE


def test_every_ambient_memory_stage_is_declared():
    root = Path(__file__).resolve().parents[2]
    tree = ast.parse((root / "nora/app/fire.py").read_text())
    recorded = {
        value.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "STAGE_UNAVAILABLE"
        and len(node.args) == 2 and isinstance(node.args[1], ast.Dict)
        for key, value in zip(node.args[1].keys, node.args[1].values, strict=True)
        if isinstance(key, ast.Constant) and key.value == "stage" and isinstance(value, ast.Name)
    }
    assert {"STAGE_FIRE_MEMORY", "STAGE_FIRE_PEOPLE"} <= recorded
    assert STAGE_FIRE_MEMORY != STAGE_FIRE_PEOPLE
