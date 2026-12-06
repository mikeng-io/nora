"""The test cost budget: levels, classes, the previous record and the shrinking baseline."""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import test_budget
from scripts.test_budget import Record

REPO = "example/nora"
TEST = "tests/unit/test_widget.py::test_widget"
FILE = "tests/unit/test_widget.py"
#: Over budget, under half and between, for a unit test and a unit file.
COSTS = {"tests": (0.9, 0.1, 0.4), "files": (45.0, 5.0, 20.0)}
KEYS = {"tests": TEST, "files": FILE}
SHA = "a" * 40


def _record(kind: str, cost: float | None) -> Record:
    values = {} if cost is None else {KEYS[kind]: cost}
    return Record(values, {}) if kind == "tests" else Record({}, values)


def _baseline(**entries: dict) -> dict:
    return {"tests": {}, "files": {}, **entries}


@pytest.mark.parametrize(("path", "test", "file"), [
    ("tests/unit/test_a.py::test_a", 0.5, 30),
    ("tests/domain/test_a.py", 0.5, 30),
    ("tests/infra/test_a.py", 5, 60),
    ("tests/integration/subject/test_a.py::TestA::test_a[x]", 10, 120),
    ("tests/evals/test_a.py", 2, 60),
    ("tests/architecture/test_a.py", 2, 60),
    ("tests/test_a.py::test_a", 2, 60),
])
def test_each_directory_has_its_level_budget(path, test, file):
    assert (test_budget.budget("tests", path), test_budget.budget("files", path)) == (test, file)


@pytest.mark.parametrize("kind", ["tests", "files"])
@pytest.mark.parametrize(("label", "now", "before", "baselined"), [
    ("violation", "over", "over", False),
    ("watch", "over", "between", False),
    ("new", "over", None, False),  # a renamed test: absent before
    ("baselined", "over", "over", True),
    ("removable", "under", "under", True),
    ("stale", None, None, True),
])
def test_each_over_budget_entry_and_baseline_entry_takes_one_class(
    kind, label, now, before, baselined,
):
    over, under, between = COSTS[kind]
    cost = {"over": over, "under": under, "between": between, None: None}
    baseline = _baseline(**{kind: {KEYS[kind]: {"reason": "costly"}}} if baselined else {})
    judged = test_budget.judge(_record(kind, cost[now]), _record(kind, cost[before]), baseline)
    if kind == "files" and label == "watch":
        label = "new"
    assert {name: len(entries) for name, entries in judged.classes.items() if entries} == {
        label: 1,
    }
    assert repr(KEYS[kind]) in judged.classes[label][0]
    assert judged.violation is (label == "violation")


@pytest.mark.parametrize(("level", "current", "previous", "label"), [
    pytest.param("unit", 0.80, 0.80, "violation", id="both-over-margin"),
    pytest.param("unit", 0.68, 0.91, "watch", id="current-below-margin"),
    pytest.param("unit", 0.91, 0.68, "watch", id="previous-below-margin"),
    pytest.param("unit", 0.5018, 0.5006, "watch", id="both-round-to-budget"),
    pytest.param("unit", 0.75, 0.80, "watch", id="current-at-margin"),
    pytest.param("unit", 0.80, 0.75, "watch", id="previous-at-margin"),
    pytest.param("unit", 0.50, 0.80, None, id="current-at-budget"),
    pytest.param("contract", 3.08, 3.04, "violation", id="slow-contract-test"),
])
def test_unbaselined_test_costs_require_a_margin_on_both_runs(level, current, previous, label):
    node = f"tests/{level}/test_widget.py::test_widget"
    judged = test_budget.judge(
        Record({node: current}, {}), Record({node: previous}, {}), _baseline(),
    )
    populated = {name: len(entries) for name, entries in judged.classes.items() if entries}
    assert populated == ({label: 1} if label is not None else {})
    assert judged.violation is (label == "violation")


def test_a_baseline_entry_absent_from_only_one_record_is_neither_stale_nor_removable():
    baseline = _baseline(tests={TEST: {"reason": "costly"}})
    judged = test_budget.judge(_record("tests", None), _record("tests", 0.1), baseline)
    assert not any(judged.classes.values())


def _run(run_id: int, created: str, **updates) -> dict:
    return {
        "id": run_id, "created_at": f"2026-12-07T{created}:00Z", "run_attempt": 1,
        "path": test_budget.WORKFLOW, "event": "push", "head_branch": "master",
        "head_sha": SHA, "status": "completed", "conclusion": "success",
        "head_repository": {"full_name": REPO}, "repository": {"full_name": REPO}, **updates,
    }


def _archive(files: dict[str, dict]) -> bytes:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, json.dumps(data))
    return archive.getvalue()


class GitHub:
    """Answer the run, run-list, artifact-list and artifact-zip calls the real API serves."""

    def __init__(self, current: dict, runs: list[dict], records: dict[int, dict]) -> None:
        self.current, self.runs, self.records = current, runs, records
        self.downloads: list[int] = []
        self.broken: set[int] = set()

    def __call__(self, repo, command, path, *args, binary=False):
        prefix = f"repos/{REPO}/actions/"
        if command != "api" or args or not path.startswith(prefix):
            raise RuntimeError(f"gh {command} {path} is not served")
        endpoint = path.removeprefix(prefix)
        if binary:
            run_id = int(endpoint.split("/")[1])
            self.downloads.append(run_id)
            if run_id in self.broken:
                raise RuntimeError("gh api failed: artifact download refused")
            return _archive(self.records[run_id])
        if endpoint == f"runs/{self.current['id']}":
            return json.dumps(self.current)
        if endpoint.startswith("workflows/complete.yml/runs?"):
            page = parse_qs(urlparse(endpoint).query)["page"]
            return json.dumps({"workflow_runs": self.runs if page == ["1"] else []})
        run_id = int(endpoint.split("/")[1]) if endpoint.startswith("runs/") else 0
        if endpoint != f"runs/{run_id}/artifacts?name=complete-durations&per_page=100":
            raise RuntimeError(f"gh api {path} is not served")
        artifacts = [{"id": run_id, "name": "complete-durations",
                      "expired": self.records[run_id] == "expired"}
                     ] if run_id in self.records else []
        return json.dumps({"artifacts": artifacts})


def _published(costs: dict | None = None) -> dict:
    return {test_budget.COSTS: costs or {}, test_budget.DURATIONS: {}}


def _history(github: GitHub) -> test_budget.History:
    return test_budget.History(Path("."), REPO, github)


@pytest.mark.parametrize(("dropped", "expected"), [
    ((), 57),
    ((57,), 50),
    ((57, 50), None),
])
def test_the_previous_record_is_the_newest_earlier_push_or_schedule_run(dropped, expected):
    current = _run(60, "10:00")
    runs = [
        _run(61, "11:00"),  # created after the current run
        current,
        _run(59, "09:00", conclusion="cancelled"),
        _run(58, "08:00", event="workflow_dispatch"),
        _run(57, "07:00", event="schedule", conclusion="failure"),
        _run(50, "06:00", run_attempt=2, updated_at="2026-12-07T12:00:00Z"),
    ]
    runs = [run for run in runs if run["id"] not in dropped]
    github = GitHub(current, runs, {run["id"]: _published() for run in runs})
    found = _history(github).previous(60)
    assert (found and found[0]) == expected
    assert github.downloads == ([] if expected is None else [expected])


@pytest.mark.parametrize("unpublished", ["expired", "lacks-costs", "lacks-durations"])
def test_a_run_that_did_not_publish_both_files_is_skipped(unpublished):
    current = _run(60, "10:00")
    runs = [current, _run(59, "09:00", head_sha="b" * 40), _run(58, "08:00")]
    records = {59: _published(), 58: _published()}
    if unpublished == "expired":
        records[59] = "expired"
    if unpublished == "lacks-costs":
        records[59] = {test_budget.DURATIONS: {}}
    if unpublished == "lacks-durations":
        records[59] = {test_budget.COSTS: {}}
    github = GitHub(current, runs, records)
    found = _history(github).previous(60)
    assert found is not None and found[0] == 58


def test_a_complete_archive_qualifies_with_a_wildcard_upload(repo):
    workflow = repo / test_budget.WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_text("path: test-*.json\n")
    sha = _commit(repo, None)
    current = _run(60, "10:00")
    runs = [current, _run(59, "09:00", head_sha=sha)]
    github = GitHub(current, runs, {59: _published({TEST: 0.9})})

    assert test_budget.History(repo, REPO, github).previous(60) == (59, Record({TEST: 0.9}, {}))


def test_history_stops_at_the_last_run_before_costs_were_published():
    current = _run(60, "10:00")
    early = _run(59, "09:00", created_at="2026-12-06T17:10:00Z")
    first = _run(58, "08:00", created_at="2026-12-06T17:10:01Z")
    github = GitHub(current, [current, early, first], {
        59: {test_budget.DURATIONS: {}}, 58: {test_budget.DURATIONS: {}},
    })
    assert _history(github).previous(60) is None
    assert github.downloads == [58]


def _check(tmp_path, github: GitHub, current: dict, *, baseline: dict | None):
    if baseline is not None:
        path = tmp_path / test_budget.BASELINE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(baseline))
    costs, durations = tmp_path / "costs.json", tmp_path / "durations.json"
    costs.write_text(json.dumps(current))
    durations.write_text(json.dumps({FILE: 1.0}))
    return test_budget.check(tmp_path, costs, durations, _history(github), 60)


def test_budget_report_states_the_margin_and_both_watch_costs(tmp_path):
    current = _run(60, "10:00")
    github = GitHub(current, [current, _run(59, "09:00")], {59: _published({TEST: 0.68})})

    lines, ok = _check(tmp_path, github, {TEST: 0.91}, baseline=_baseline())

    assert ok and "Budget verdict: green" in lines
    assert "Per-test violation rule: over 1.5× its budget on two runs in a row" in lines
    watch = lines.index("Watch: 1")
    assert lines[watch + 1] == f"- test {TEST!r}: 0.91 s, budget 0.5 s, previous 0.68 s"


def test_no_qualifying_previous_run_reports_no_history_and_stays_green(tmp_path):
    current = _run(60, "10:00")
    github = GitHub(current, [current, _run(59, "09:00", event="workflow_dispatch")],
                    {59: _published({TEST: 0.9})})
    lines, ok = _check(tmp_path, github, {TEST: 0.9}, baseline=_baseline())
    assert ok
    assert "Previous record: none, no history yet" in lines
    assert f"- test {TEST!r}: 0.90 s, budget 0.5 s, previous absent" in lines
    assert "New: 1" in lines


@pytest.mark.parametrize("baseline", [_baseline(), None])
def test_a_previous_record_that_fails_to_download_is_unavailable(tmp_path, baseline):
    current = _run(60, "10:00")
    github = GitHub(current, [current, _run(59, "09:00")], {59: _published({TEST: 0.9})})
    github.broken.add(59)
    lines, ok = _check(tmp_path, github, {TEST: 0.9}, baseline=baseline)
    assert "Budget verdict: unavailable" in lines
    assert any("artifact download refused" in line for line in lines)
    assert github.downloads == [59]
    assert not ok


def test_write_baseline_keeps_every_entry_at_or_above_half_its_budget(tmp_path):
    (tmp_path / "tests").mkdir()
    record = Record(
        {TEST: 0.25, TEST + "[cheap]": 0.24, "tests/integration/test_x.py::test_x": 6.0},
        {FILE: 15.0, "tests/infra/test_y.py": 29.0},
    )
    path = test_budget.write_baseline(tmp_path, record, 123)
    reason = {"reason": "at or above half its budget on master run 123, before the budget applied"}
    assert json.loads(path.read_text()) == {
        "tests": {TEST: reason, "tests/integration/test_x.py::test_x": reason},
        "files": {FILE: reason},
    }


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()  # noqa: S603


@pytest.fixture
def repo(tmp_path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Synthetic")
    _git(tmp_path, "config", "user.email", "synthetic@example.invalid")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/README.md").write_text("tests\n")
    return tmp_path


def _commit(repo: Path, baseline: dict | None) -> str:
    path = repo / test_budget.BASELINE
    if baseline is not None:
        path.write_text(json.dumps(baseline))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return _git(repo, "rev-parse", "HEAD")


ENTRY = {"reason": "at or above half its budget on master run 1, before the budget applied"}


@pytest.mark.parametrize(("base", "head", "errors"), [
    (_baseline(), _baseline(tests={TEST: {"reason": " "}}), 1),
    (_baseline(), _baseline(tests={TEST: ENTRY}, files={FILE: ENTRY}), 0),
    (_baseline(tests={TEST: ENTRY}, files={FILE: ENTRY}), _baseline(), 0),
    (None, _baseline(tests={TEST: ENTRY}, files={FILE: ENTRY}), 0),
    (None, _baseline(files={FILE: {"reason": ""}}), 1),
    (_baseline(), None, 1),
    (None, None, 0),
])
def test_the_baseline_only_shrinks_and_every_added_entry_has_a_reason(repo, base, head, errors):
    sha = _commit(repo, base)
    path = repo / test_budget.BASELINE
    if head is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps(head))
    assert len(test_budget.baseline_diff(repo, sha)) == errors
