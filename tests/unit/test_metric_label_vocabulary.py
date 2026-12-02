"""Report only vocabulary from the graph projection's outcomes."""

import ast
from pathlib import Path

from nora.domain.memory_admission import GRAPH_PROJECTION_OUTCOMES


def test_the_ungrounded_projection_outcome_is_declared():
    root = Path(__file__).resolve().parents[2]
    tree = ast.parse((root / "nora/infra/sql/graph_entry_about.py").read_text())
    outcome_names = {
        value.value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "MEMORY_GRAPH_PROJECTION"
        and len(call.args) == 2 and isinstance(call.args[1], ast.Dict)
        for value in ast.walk(call.args[1].values[0])
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    }
    assert "ungrounded" in outcome_names
    assert outcome_names <= set(GRAPH_PROJECTION_OUTCOMES)
