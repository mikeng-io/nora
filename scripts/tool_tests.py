"""The slowest tests of the tools around Nora, which hold back only a change to their tool.

A fault in one of these tools costs a repeated run, and nobody who talks with Nora meets it. So a
pull request that leaves the tool alone does not run them, and neither does the run a release waits
for. The nightly Complete runs every test.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

from scripts import affected_tests


class Tool(NamedTuple):
    """Test files by name, so that a new one holds back every change until somebody adds it."""

    tests: tuple[str, ...]
    made_of: tuple[str, ...]


TOOLS = (
    Tool(  # The evaluation runner and the isolated Nora it measures.
        tests=(
            "tests/integration/subject/test_eval_index_restore.py",
            "tests/integration/subject/test_eval_journey_graph.py",
            "tests/integration/subject/test_eval_journey_runner.py",
            "tests/integration/subject/test_eval_kept_templates.py",
            "tests/integration/subject/test_eval_parallel_trials.py",
            "tests/integration/subject/test_eval_plan_receipt.py",
            "tests/integration/subject/test_eval_replay_checkpoint.py",
            "tests/integration/subject/test_eval_runner.py",
            "tests/integration/subject/test_eval_seed.py",
            "tests/integration/test_eval_trial_cut.py",
        ),
        made_of=("evals/", "nora/subject/", "nora/testing/", "plugins/hk/nora_hk/evals/"),
    ),
    Tool(  # What chooses and runs the tests.
        tests=("tests/integration/test_pytest_gate.py", "tests/test_affected_tests.py"),
        made_of=("scripts/", ".githooks/", ".github/"),
    ),
)
NIGHTLY = frozenset(file for tool in TOOLS for file in tool.tests)


def _imports(path: Path) -> Iterator[str]:
    """The files under `tests/` that a module may import, whether they are there or not."""
    for node in ast.walk(ast.parse(path.read_text())) if path.is_file() else ():
        names = [alias.name for alias in node.names] if isinstance(
            node, (ast.Import, ast.ImportFrom)) else []
        if isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(f"{node.module}.{name}" for name in names)]
        yield from (f"{name.replace('.', '/')}.py" for name in names if name.startswith("tests."))


def _borrowed(repo: Path, file: str) -> set[str]:
    """A test file, the test modules it imports, and what those import."""
    found: set[str] = set()
    new = {file}
    while new:
        found |= new
        new = {name for path in new for name in _imports(repo / path)} - found
    return found


def _held(repo: Path, changed: list[str]) -> Iterator[str]:
    """The nightly tests this diff can break. No record is asked: a push's run leaves them out."""
    for tool in TOOLS:
        touched = any(path.startswith(tool.made_of) and not path.endswith(".md")
                      for path in changed)
        for file in tool.tests:
            if (repo / file).is_file() and (
                touched or not _borrowed(repo, file).isdisjoint(changed)
            ):
                yield file


def settle(repo: Path, files: Iterable[str], changed: list[str]) -> tuple[list[str], list[str]]:
    """What a pull request with this diff runs of `files`, and what it leaves to the night."""
    files = set(files)
    if not changed or any(map(affected_tests._stays_all, changed)):
        return sorted(files), []
    held = set(_held(repo, changed))
    waiting = files & (NIGHTLY - held)
    return sorted((files | held) - waiting), sorted(waiting)
