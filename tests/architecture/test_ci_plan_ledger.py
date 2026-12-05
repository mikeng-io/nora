"""Verification of known-red diffs, complete backend reports and run history."""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from dataclasses import replace
from datetime import date
from xml.etree import ElementTree as ET

import pytest

from scripts import ci_ledger, ci_plan
from tests.architecture.test_known_red_entries_are_owned_and_dated import ENTRY, NODE

FILE, _, NAME = NODE.partition("::")
SIGNATURE = f"AssertionError {FILE}:18"
SECOND = NODE + "[2]"
TODAY = date(2026, 1, 15)
REPO = "example/nora"


def _xml(outcomes: dict[str, str]) -> bytes:
    suite = ET.Element("testsuite", tests=str(len(outcomes)), errors="0",
                       failures=str(sum(outcome == "failure" for outcome in outcomes.values())))
    for name, outcome in outcomes.items():
        case = ET.SubElement(suite, "testcase", {
            "name": name, "file": FILE, "classname": "tests.unit.test_widget",
        })
        if outcome == "failure":
            ET.SubElement(case, outcome).text = f">   assert False\n\n{FILE}:18: AssertionError"
        elif outcome == "skipped":
            ET.SubElement(case, outcome)
    return ET.tostring(suite)


def _master_run(**updates):
    return {
        "id": 123,
        "run_number": 10,
        "run_attempt": 1,
        "path": ".github/workflows/ci.yml",
        "event": "workflow_dispatch",
        "head_branch": "master",
        "head_repository": {"full_name": REPO},
        "repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "failure",
        **updates,
    }


class _RunAPI:
    def __init__(self, run, outcome):
        self.run = run
        self.outcome = outcome
        self.calls = []

    def __call__(self, repo, command, path, *args, binary=False):
        self.calls.append(path)
        endpoints = {
            f"repos/{REPO}/actions/runs/123": self.run,
            f"repos/{REPO}/actions/runs/123/artifacts?per_page=100": [
                {"artifacts": [{"id": 124, "name": "backend-acceptance", "expired": False}]},
            ],
        }
        assert command == "api"
        if path == f"repos/{REPO}/actions/artifacts/124/zip":
            assert binary and not args
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("backend-results/phase-0.xml", _xml({NAME: self.outcome}))
            return archive.getvalue()
        assert not binary
        assert args == (
            ("--paginate", "--slurp") if path.endswith("per_page=100") else ()
        )
        return json.dumps(endpoints[path])


@pytest.mark.parametrize(("updates", "outcome", "accept"), [
    ({}, "failure", True),
    ({"conclusion": "success"}, "passed", False),
    ({"head_branch": "feature"}, "failure", False),
    ({"head_repository": {"full_name": "fork/nora"}}, "failure", False),
    ({"path": ".github/workflows/other.yml"}, "failure", False),
    ({"event": "pull_request"}, "failure", False),
    ({"event": "push"}, "failure", False),
    ({"status": "in_progress"}, "failure", False),
    ({"conclusion": "cancelled"}, "failure", False),
])
def test_new_ledger_entry_requires_a_failed_node_in_a_complete_master_run(
    tmp_path, updates, outcome, accept,
):
    git_api = _RunAPI(_master_run(**updates), outcome)
    reports = ci_ledger.GitHubReports(tmp_path, REPO, git_api)
    entry = ci_ledger.parse_ledger(ENTRY)
    errors = ci_ledger.check_ledger({}, entry, [ci_ledger.LEDGER], TODAY, reports.failed_on_master)
    assert errors == ([] if accept else [
        f"run 123 does not prove a master failure for {NODE!r}",
    ])
    if updates.get("event") == "push":
        assert git_api.calls[-1].endswith("/artifacts?per_page=100")
    elif updates and outcome == "failure":
        assert len(git_api.calls) == 1
    else:
        assert git_api.calls[-1].endswith("/artifacts/124/zip")


@pytest.mark.parametrize(("operation", "extra_paths", "expected"), [
    ("unchanged", [], ["expired", "expired"]),
    ("redate", [], ["expired", "added changed"]),
    ("remove-expired", [], []),
    ("remove-expired", ["docs/guide/nora.md"], ["expired"]),
    ("remove-live", [], ["expired", "expired"]),
    ("remove-and-add", [], ["expired"]),
])
def test_ledger_diff_only_exempts_removing_expired_entries(operation, extra_paths, expected):
    entry = ci_ledger.parse_ledger(ENTRY)[NODE]
    expired = replace(entry, expires=date(2026, 1, 14))
    third = NODE + "[3]"
    base = {NODE: expired, SECOND: expired, third: entry}
    head = dict(base)
    if operation == "redate":
        head[NODE] = replace(expired, added=date(2026, 1, 2))
        del head[SECOND]
    elif operation.startswith("remove-"):
        del head[third if operation == "remove-live" else SECOND]
        if operation == "remove-and-add":
            head[NODE + "[4]"] = entry
    errors = ci_ledger.check_ledger(
        base, head, [ci_ledger.LEDGER, *extra_paths], TODAY,
        lambda _: {node: {SIGNATURE} for node in head},
    )
    assert [error.partition(":")[0] for error in errors] == expected


@pytest.mark.parametrize(("kind", "initial", "rerun", "reached", "red", "noise", "covered"), [
    ("red", "passed", None, True, False, False, False),
    ("red", SIGNATURE, None, True, False, False, True),
    ("red", "TypeError tests/unit/test_widget.py:18", "passed", True, True, False, False),
    ("red", "AssertionError tests/unit/test_widget.py:19", None, False, True, False, False),
    ("red", None, None, False, True, False, False),
    ("flaky", SIGNATURE, None, False, False, False, True),
    ("flaky", SIGNATURE, SIGNATURE, True, True, False, False),
    ("flaky", SIGNATURE, "passed", True, False, False, False),
    ("flaky", SIGNATURE, "skipped", True, True, False, False),
    (None, SIGNATURE, None, False, True, False, False),
    (None, SIGNATURE, "passed", True, False, True, False),
    (None, SIGNATURE, "passed", False, False, True, False),
    (None, SIGNATURE, SIGNATURE, True, True, False, False),
])
def test_backend_verdict_uses_signatures_and_observed_shard_reruns(
    kind, initial, rerun, reached, red, noise, covered,
):
    initial_report = (
        ci_ledger.Results(passed={NODE}) if initial == "passed"
        else ci_ledger.Results(failed={NODE: {initial}})
    )
    reports = [initial_report]
    if rerun is not None:
        reports.append(
            ci_ledger.Results(passed={NODE}) if rerun == "passed"
            else ci_ledger.Results() if rerun == "skipped"
            else ci_ledger.Results(failed={NODE: {rerun}})
        )
    entry = ci_ledger.parse_ledger(ENTRY)[NODE]
    entries = {NODE: replace(entry, kind=kind)} if kind else {}
    verdict = ci_ledger.compare_attempts(reports, entries, lambda node: node == NODE and reached)
    assert verdict.red == ({NODE} if red else set())
    assert verdict.noise == ({NODE} if noise else set())
    assert verdict.covered == ({NODE} if covered else set())


def test_junit_recovers_a_parameterized_class_node_and_the_failing_line():
    suite = ET.fromstring(_xml({NAME + "[A::B]": "failure"}))  # noqa: S314 — local fixture
    suite[0].set("classname", "tests.unit.test_widget.TestOuter.TestInner")
    suite[0].set("line", "6")
    suite[0][0].text = f"{FILE}:7: TypeError\n\n\n{suite[0][0].text}"
    parsed = ci_ledger.read_junit([ET.tostring(suite)])
    assert parsed.failed == {f"{FILE}::TestOuter::TestInner::{NAME}[A::B]": {SIGNATURE}}
    assert not parsed.passed


def _save_attempt(root, attempt, outcome, *, rc=None):
    directory = root / "backend-reports" / f"backend-acceptance-{attempt}"
    directory.mkdir(parents=True)
    expected = 1 if outcome == "failure" else 0
    (directory / "pytest-exit").write_text(str(expected if rc is None else rc))
    (directory / "phase-0.xml").write_bytes(_xml({NAME: outcome}))
    if expected == 0:
        (directory / "phase-1.xml").write_bytes(_xml({NAME + "[serial]": "passed"}))


@pytest.mark.parametrize(("outcome", "rc", "condition", "expected"), [
    ("passed", None, "normal", 0),
    ("failure", None, "normal", 0),  # covered, legacy gate stops after the parallel phase
    ("failure", None, "no entry", 1),
    ("failure", None, "service failure", 1),
    ("failure", 2, "normal", 1),
    ("passed", None, "stale artifact", 1),
    ("passed", None, "missing phase", 1),
    ("passed", None, "incomplete cases", 1),
    ("passed", None, "refused portal", 1),
])
def test_verify_command_joins_complete_reports_without_waiving_other_jobs(
    monkeypatch, tmp_path, capsys, outcome, rc, condition, expected,
):
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir()
    ledger.write_text("" if condition == "no entry" else ENTRY)
    _save_attempt(tmp_path, 1, outcome, rc=rc)
    report = tmp_path / "backend-reports/backend-acceptance-1"
    if condition == "missing phase":
        (report / "phase-1.xml").unlink()
    if condition == "incomplete cases":
        data = (report / "phase-0.xml").read_text().replace('tests="1"', 'tests="2"')
        (report / "phase-0.xml").write_text(data)
    plan = dict.fromkeys(ci_plan.JOBS, True)
    needs = {name: {"result": "success"} for name in (*plan, "classify")}
    needs["ory"] = {
        "result": "failure" if condition == "service failure" else "success",
        "outputs": {
            "acceptance_attempt": "2" if condition == "stale artifact" else "1",
        },
    }
    if condition == "refused portal":
        needs["portal"]["result"] = "cancelled"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify"])
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/example")
    monkeypatch.setenv("PLAN", json.dumps(plan))
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    assert ci_plan.main() == expected
    assert "### Backend ledger" in capsys.readouterr().out


def test_verify_download_orders_reruns_and_cannot_count_other_jobs_as_a_pass(tmp_path):
    _save_attempt(tmp_path, 10, "passed")
    _save_attempt(tmp_path, 2, "failure")
    directory = tmp_path / "backend-reports"
    (directory / "backend-acceptance-ory-journey-10").mkdir()
    attempts = ci_ledger.downloaded_attempts(directory, 10)
    verdict = ci_ledger.compare_attempts(attempts, {}, lambda _: True)
    assert verdict.noise == {NODE}
    assert not verdict.red
    with pytest.raises(ValueError, match="attempt 11 is missing"):
        ci_ledger.downloaded_attempts(directory, 11)


def test_master_candidates_count_distinct_recent_noise_and_three_consecutive_passes():
    entry = ci_ledger.parse_ledger(ENTRY)[NODE]
    removed = NODE + "[remove]"
    recent = NODE + "[recent]"
    old = NODE + "[old]"
    first = ci_ledger.Results(failed={recent: {SIGNATURE}, old: {SIGNATURE}, NODE: {SIGNATURE}})
    last = ci_ledger.Results(passed={removed, recent, old, NODE})
    entries = {removed: entry, NODE: entry}
    current = ci_ledger.summarize(TODAY, [first, last], entries)
    previous = ci_ledger.RunResult(date(2026, 1, 1), {recent}, {removed, NODE})
    oldest = ci_ledger.RunResult(date(2025, 12, 31), {old}, {removed, NODE})
    assert ci_ledger.candidates([current, previous, oldest], entries, TODAY) == (
        [recent], [removed],
    )
    assert ci_ledger.candidates([current, previous], entries, TODAY) == ([recent], [])


def test_ledger_command_compares_the_checked_out_pr_against_the_base(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    git("init", "-q")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "synthetic@example.invalid")
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir()
    ledger.write_text("")
    git("add", ci_ledger.LEDGER)
    git("commit", "-qm", "empty ledger")
    original = git("rev-parse", "HEAD")

    def check(base):
        monkeypatch.setattr("sys.argv", ["ci_plan", "ledger", "--base", base])
        return ci_plan.main()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    assert check(original) == 0
    ledger.write_text(ENTRY)
    git("add", ci_ledger.LEDGER)
    git("commit", "-qm", "historic ledger")
    base = git("rev-parse", "HEAD")
    ledger.write_text(ENTRY.replace("added = 2026-01-01", "added = 2026-01-02"))
    git("add", ci_ledger.LEDGER)
    git("commit", "-qm", "redate expired entry")
    assert check(base) == 1


@pytest.mark.parametrize(("event", "missing", "accept"), [
    ("push", False, True),
    ("schedule", False, True),
    ("push", True, False),
    ("pull_request", False, False),
])
def test_sharded_ledger_sources_require_complete_master_ci(tmp_path, event, missing, accept):
    from scripts.ci_shards import SHARDS

    run = _master_run(event=event)
    shard_ids = range(SHARDS - int(missing))
    artifacts = [{"name": f"backend-acceptance-shard-{i}-1", "id": 1000 + i, "expired": False}
                 for i in shard_ids]

    def gh(repo, command, endpoint, *flags, binary=False):
        assert command == "api"
        if endpoint.endswith("/runs/123"):
            return json.dumps(run)
        if endpoint.endswith("/artifacts?per_page=100"):
            assert flags == ("--paginate", "--slurp")
            return json.dumps([{"artifacts": artifacts}])
        assert binary and endpoint.endswith("/zip")
        shard = int(endpoint.split("/")[-2]) - 1000
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            reports = {NAME: "failure"} if shard == 0 else {f"{NAME}[{shard}]": "passed"}
            bundle.writestr("phase-0.xml", _xml(reports))
            bundle.writestr("pytest-exit", "0" if shard else "1")
        return archive.getvalue()

    reports = ci_ledger.GitHubReports(tmp_path, REPO, gh)
    assert reports.failed_on_master(123) == ({NODE: {SIGNATURE}} if accept else {})


@pytest.mark.parametrize(("known", "missing", "verdict"), [
    (False, False, 1), (True, False, 0), (True, True, 1),
])
def test_the_checks_join_uses_the_ledger_for_complete_shards(
    tmp_path, monkeypatch, capsys, known, missing, verdict,
):
    from scripts.ci_shards import SHARDS

    reports = tmp_path / "backend-reports"
    for index in range(SHARDS - int(missing)):
        shard = reports / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        cases = {f"{NAME}[{index}]": "passed"} if index else {NAME: "failure"}
        (shard / "phase-0.xml").write_bytes(_xml(cases))
        (shard / "pytest-exit").write_text("0" if index else "1")
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir(parents=True)
    ledger.write_text(ENTRY if known else "")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify"])
    monkeypatch.setenv("PLAN", json.dumps(dict.fromkeys(ci_plan.JOBS, False)))
    needs = {job: {"result": "skipped"} for job in ci_plan.JOBS}
    needs.update({
        "classify": {"result": "success"},
        "complete-plan": {"result": "success"},
        "complete-record": {"result": "success", "outputs": {"attempt": "1"}},
    })
    monkeypatch.setenv("NEEDS", json.dumps(needs))

    assert ci_plan.main() == verdict
    output = capsys.readouterr().out
    if missing:
        assert "missing shard report evidence" in output
    else:
        assert f"Covered failures: {int(known)}" in output
        assert f"Uncovered or repeated failures: {int(not known)}" in output


def test_edited_source_run_requires_fresh_failure_evidence():
    base = ci_ledger.parse_ledger(ENTRY)
    entry = base[NODE]
    head = {NODE: replace(entry, source_run=124)}
    checked = []

    def read(run):
        checked.append(run)
        return {NODE: {SIGNATURE}} if run == 123 else {}

    errors = ci_ledger.check_ledger(base, head, [ci_ledger.LEDGER], TODAY, read)
    assert checked == [124]
    assert errors == [f"run 124 does not prove a master failure for {NODE!r}"]


@pytest.mark.parametrize("new", [False, True])
def test_ledger_refuses_an_invented_signature_even_when_the_node_failed(tmp_path, new):
    verified = ci_ledger.parse_ledger(ENTRY)
    base = {} if new else verified
    fabricated = f"TypeError {FILE}:19"
    head = {NODE: replace(verified[NODE], signatures=frozenset({SIGNATURE, fabricated}))}
    api = _RunAPI(_master_run(), "failure")
    reports = ci_ledger.GitHubReports(tmp_path, REPO, api)

    assert ci_ledger.check_ledger({}, verified, [ci_ledger.LEDGER], TODAY,
                                  reports.failed_on_master) == []
    assert ci_ledger.check_ledger(base, head, [ci_ledger.LEDGER], TODAY,
                                  reports.failed_on_master) == [
        f"run 123 does not prove the claimed signatures for {NODE!r}",
    ]
