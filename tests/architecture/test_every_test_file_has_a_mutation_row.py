"""Every test file is named by a mutation row in `scripts/mutations/`, or listed in
the baseline of files that have none yet.

A test earns its place when it is shown to fail, and a mutation row is that proof
kept beside the code. The baseline only shrinks: an entry whose file gained a row,
is gone or is listed twice fails here; an added entry fails the pull-request check.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts.mutation_row_baseline import (
    BASELINE,
    find_test_files,
    named_files,
    read_baseline,
    rows_name,
    rule_problems,
)

ROOT = Path(__file__).resolve().parents[2]


def _problems(root: Path) -> list[str]:
    return rule_problems(find_test_files(root), rows_name(root), read_baseline(root))


def test_every_test_file_is_named_by_a_mutation_row_or_listed_in_the_baseline() -> None:
    tests = find_test_files(ROOT)
    assert len(tests) > 1000, f"only {len(tests)} test files found; the pattern is stale"
    assert rows_name(ROOT) & tests, "no mutation row names any test file; the parser is stale"
    problems = _problems(ROOT)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(("target", "named"), [
    ("tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("tests/unit/test_a.py::test_x -k hanging_store", {"tests/unit/test_a.py"}),
    ("-k tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("-m tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("tests/unit/test_a.py::t tests/test_b.py", {"tests/unit/test_a.py", "tests/test_b.py"}),
    ("tests/unit -q", {"tests/unit"}),
    ("tests/unit/test_a.py --deselect tests/unit/test_b.py::t", {"tests/unit/test_a.py"}),
    ("--ignore tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("--ignore=tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("--unknown tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("-p tests/unit/test_b.py tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("-x tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("-xq tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("--lf tests/unit/test_a.py", {"tests/unit/test_a.py"}),
    ("go:deploy/bridge ./cmd/bridge -run TestX", set()),
])
def test_a_row_names_the_positional_files_of_its_target(target: str, named: set[str]) -> None:
    assert named_files(target) == named


def _tree(root: Path, tests: list[str], targets: list[str], baseline: list[str] | None) -> Path:
    for test in tests:
        (root / test).parent.mkdir(parents=True, exist_ok=True)
        (root / test).write_text("")
    (root / "scripts/mutations").mkdir(parents=True)
    rows = [{"name": "n", "file": "f", "old": "a", "new": "b", "target": t} for t in targets]
    (root / "scripts/mutations/t.json").write_text(json.dumps(rows))
    if baseline is not None:
        (root / BASELINE).write_text("".join(f"{line}\n" for line in baseline))
    return root


def test_a_new_test_file_without_a_row_is_red_and_its_row_turns_it_green(tmp_path: Path) -> None:
    held = ["tests/unit/test_old.py"]
    assert _problems(_tree(tmp_path / "before", held, held, [])) == []
    added = [*held, "tests/unit/test_new_file.py"]
    assert _problems(_tree(tmp_path / "red", added, held, [])) == [
        "tests/unit/test_new_file.py: no mutation row names it; add a row under scripts/mutations/"
    ]
    assert _problems(_tree(tmp_path / "green", added, added, [])) == []


@pytest.mark.parametrize(("tests", "targets", "baseline", "problem"), [
    (["tests/unit/test_a.py"], ["tests/unit/test_a.py::t"], ["tests/unit/test_a.py"],
     "a row names it now"),
    (["tests/unit/test_a.py"], ["tests/unit/test_a.py"], ["tests/unit/test_gone.py"],
     "not a test file"),
    (["tests/unit/test_a.py"], [], ["tests/unit/test_a.py", "tests/unit/test_a.py"],
     "listed 2 times"),
    (["tests/unit/test_a.py"], ["tests/unit/test_a.py"], None, "is missing"),
])
def test_the_baseline_only_shrinks(
    tmp_path: Path, tests: list[str], targets: list[str], baseline: list[str] | None,
    problem: str,
) -> None:
    problems = _problems(_tree(tmp_path, tests, targets, baseline))
    assert len(problems) == 1 and problem in problems[0], problems


def test_every_pull_request_checks_the_baseline_against_its_base() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = next(
        step for step in workflow["jobs"]["contracts"]["steps"]
        if step.get("run", "").startswith("python3 -m scripts.mutation_row_baseline ")
    )
    assert step["if"] == "github.event_name == 'pull_request'"
    assert step["env"] == {"BASE_SHA": "${{ github.event.pull_request.base.sha }}"}
    assert step["run"].endswith('--base "$BASE_SHA"')
    assert not step.get("continue-on-error", False)
