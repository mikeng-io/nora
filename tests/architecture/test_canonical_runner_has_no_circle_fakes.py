"""The canonical seed path uses production writers."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_CIRCLE = "nora.subject.circle"
_NAMES = {"CircleMemory", "seed_job", "external_boundaries"}


def test_canonical_runner_has_no_circle_fakes() -> None:
    for path in ("evals/runner.py", "nora/subject/seed.py"):
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert node.module != _CIRCLE, path
                assert not node.level or node.module != "circle", path
                if node.module == "nora.subject" or (node.level and node.module is None):
                    assert all(alias.name != "circle" for alias in node.names), path
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert all(alias.name not in _NAMES | {_CIRCLE} for alias in node.names), path
            if isinstance(node, ast.Attribute):
                assert node.attr not in _NAMES, path
