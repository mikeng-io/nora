"""The slow tests of the tools around Nora, which hold back only a change to their tool.

A fault in one of these tools costs a repeated run, and nobody who talks with Nora meets it. So a
pull request that leaves the tool alone does not run them, and neither does the run a release waits
for. The nightly Complete runs every test.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from scripts import affected_tests


class Tool(NamedTuple):
    tests: tuple[str, ...]
    made_of: tuple[str, ...]


TOOLS = (
    Tool(  # The evaluation runner and the isolated Nora it measures.
        tests=("tests/integration/subject/", "tests/integration/test_eval_"),
        made_of=("evals/", "nora/subject/", "nora/testing/"),
    ),
    Tool(  # What chooses and runs the tests, and the commit hooks.
        tests=(
            "tests/infra/test_pii_hooks.py", "tests/integration/test_gate_receipt.py",
            "tests/integration/test_pytest_gate.py", "tests/test_affected_tests.py",
        ),
        made_of=("scripts/", ".githooks/", ".github/"),
    ),
)
_EVERY = tuple(prefix for tool in TOOLS for prefix in tool.tests)


def is_tool_test(file: str) -> bool:
    return file.startswith(_EVERY)


def left_to_the_night(files: Iterable[str], changed: list[str]) -> set[str]:
    """The tool tests among `files` that a pull request with this diff does not run."""
    if not changed or any(
        affected_tests._stays_all(path)
        # Any test may use a changed helper.
        or (path.startswith("tests/") and affected_tests.needs_record(path))
        for path in changed
    ):
        return set()
    waiting = tuple(prefix for tool in TOOLS for prefix in tool.tests
                    if not any(path.startswith(tool.made_of) for path in changed))
    return {file for file in files if waiting and file.startswith(waiting)} - set(changed)
