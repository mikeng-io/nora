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


def _xml(outcomes: dict[str, str], file: str = FILE, line: int = 18) -> bytes:
    suite = ET.Element("testsuite", tests=str(len(outcomes)), errors="0",
                       failures=str(sum(outcome == "failure" for outcome in outcomes.values())))
    for name, outcome in outcomes.items():
        case = ET.SubElement(suite, "testcase", {
            "name": name, "file": file, "classname": file.removesuffix(".py").replace("/", "."),
        })
        if outcome == "failure":
            ET.SubElement(case, outcome).text = f">   assert False\n\n{file}:{line}: AssertionError"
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
            f"repos/{REPO}/actions/runs/123/jobs?per_page=100": {"jobs": [
                {"name": "complete-plan", "conclusion": "skipped"},
            ]},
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
            ("--paginate", "--slurp") if "/artifacts?" in path else ()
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
    if accept:
        assert git_api.calls[-1].endswith("/artifacts/124/zip")
    if updates.get("event") == "push":
        assert git_api.calls[-1].endswith("/jobs?per_page=100")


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
    ("flaky", SIGNATURE, "passed", True, False, True, False),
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
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "automatic"])
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")
    monkeypatch.setenv("PLAN", json.dumps(plan))
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    assert ci_plan.main() == expected
    output = capsys.readouterr().out
    assert "### Backend ledger" in output
    assert "candidate" not in output.lower()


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


@pytest.mark.parametrize(("workflow", "event", "plan", "missing", "accept"), [
    (ci_ledger.CI_WORKFLOW, "push", "success", False, True),
    (ci_ledger.COMPLETE_WORKFLOW, "schedule", "success", False, True),
    (ci_ledger.CI_WORKFLOW, "push", "skipped", False, False),
    (ci_ledger.COMPLETE_WORKFLOW, "push", "success", True, False),
    (ci_ledger.COMPLETE_WORKFLOW, "pull_request", "success", False, False),
])
def test_sharded_ledger_sources_require_complete_master_ci(
    tmp_path, workflow, event, plan, missing, accept,
):
    from scripts.ci_shards import SHARDS

    run = _master_run(event=event, path=workflow)
    shard_ids = range(SHARDS - int(missing))
    artifacts = [{"name": f"backend-acceptance-shard-{i}-1", "id": 1000 + i, "expired": False}
                 for i in shard_ids]

    def gh(repo, command, endpoint, *flags, binary=False):
        assert command == "api"
        if endpoint.endswith("/runs/123"):
            return json.dumps(run)
        if endpoint.endswith("/jobs?per_page=100"):
            return json.dumps({"jobs": [{"name": "complete-plan", "conclusion": plan}]})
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


@pytest.mark.parametrize(("event", "complete_push", "damage", "verdict", "line"), [
    ("push", "true", "", 0, "Verdict: green"),
    ("push", "true", "uncovered", 1, "Verdict: red"),
    ("push", "true", "missing-report", 1, "missing shard report evidence"),
    ("push", "true", "missing-record", 1, "infrastructure failure"),
    ("push", "true", "record-output", 1, "Unavailable:"),
    ("push", "true", "cancelled-shard", 1, "Verdict: green"),
    ("push", "true", "classify-failure", 1, "Verdict: green"),
    ("schedule", "false", "skipped", 1, "infrastructure failure"),
    ("workflow_dispatch", "false", "skipped", 1, "infrastructure failure"),
    ("push", "false", "skipped", 0, ""),
])
def test_complete_join_requires_every_job_and_ledger_evidence(
    tmp_path, monkeypatch, capsys, event, complete_push, damage, verdict, line,
):
    from scripts.ci_shards import SHARDS

    reports = tmp_path / "backend-reports"
    for index in range(SHARDS - int(damage == "missing-report")):
        shard = reports / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        cases = {f"{NAME}[{index}]": "passed"} if index else {NAME: "failure"}
        (shard / "phase-0.xml").write_bytes(_xml(cases))
        (shard / "pytest-exit").write_text("0" if index else "1")
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir(parents=True)
    ledger.write_text("" if damage == "uncovered" else ENTRY)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.setenv("COMPLETE_PUSH", complete_push)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "complete"])
    needs = {job: {"result": "skipped" if damage == "skipped" else "success"}
             for job in ("complete-plan", "complete-shard", "complete-record")}
    needs["classify"] = {"result": "success"}
    needs["complete-record"]["outputs"] = {"attempt": "1"}
    if damage == "missing-record":
        del needs["complete-record"]
    if damage == "record-output":
        del needs["complete-record"]["outputs"]
    if damage == "cancelled-shard":
        needs["complete-shard"]["result"] = "cancelled"
    if damage == "classify-failure":
        needs["classify"]["result"] = "failure"
    monkeypatch.setenv("NEEDS", json.dumps(needs))

    assert ci_plan.main() == verdict
    output = capsys.readouterr().out
    if line:
        assert line in output
    else:
        assert output == ""


@pytest.mark.parametrize(("automatic", "complete", "plan", "verdict"), [
    ("success", "success", "success", "success"),
    ("failure", "success", "success", "failure"),
    ("success", "success", "skipped", "failure"),
    ("success", "failure", "success", "failure"),
    ("success", "queued", None, "pending"),
    (None, "success", "success", "pending"),
    ("success", None, None, "pending"),
    ("success", "wrong-sha", "success", "pending"),
])
def test_release_waits_for_both_exact_base_push_runs(
    tmp_path, monkeypatch, automatic, complete, plan, verdict,
):
    sha = "a" * 40
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)

    def gh(repo, command, endpoint, *flags):
        assert repo == tmp_path and command == "api" and not flags
        if endpoint == f"repos/{REPO}/actions/runs/124/jobs?per_page=100":
            return json.dumps({"jobs": [{"name": "complete-plan", "conclusion": plan}]})
        prefix = f"repos/{REPO}/actions/workflows/"
        query = f"?branch=master&event=push&head_sha={sha}&per_page=1"
        assert endpoint in (f"{prefix}ci.yml/runs{query}", f"{prefix}complete.yml/runs{query}")
        is_complete = endpoint.startswith(f"{prefix}complete.yml")
        result = complete if is_complete else automatic
        run = _master_run(
            id=124 if is_complete else 123, event="push",
            path=ci_ledger.COMPLETE_WORKFLOW if is_complete else ci_ledger.CI_WORKFLOW,
            head_sha="b" * 40 if result == "wrong-sha" else sha,
            status="queued" if result == "queued" else "completed", conclusion=result,
        )
        return json.dumps({"workflow_runs": [run] if result else []})

    monkeypatch.setattr(ci_plan.testmon_record, "_gh", gh)
    assert ci_plan.base_run_verdict(ci_plan._base_run(tmp_path, sha)) == verdict


def test_candidate_history_and_new_sources_cross_the_workflow_split(tmp_path):
    from scripts.ci_shards import SHARDS

    removed = NODE + "[remove]"
    entries = {removed: ci_ledger.parse_ledger(ENTRY)[NODE]}
    before = _master_run(id=121, event="push", created_at="2026-01-13T01:00:00Z", head_sha="a" * 40)
    dispatch = _master_run(id=123, created_at="2026-01-14T01:00:00Z", head_sha="b" * 40)
    current = _master_run(
        id=125, run_number=1, path=ci_ledger.COMPLETE_WORKFLOW,
        event="push", created_at="2026-01-15T01:00:00Z",
    )

    def gh(repo, command, endpoint, *flags, binary=False):
        assert repo == tmp_path and command == "api"
        path = endpoint.removeprefix(f"repos/{REPO}/actions/")
        if path.startswith("workflows/"):
            assert "--slurp" in flags
            runs = [before, dispatch] if path.startswith("workflows/ci.yml/") else [current]
            return json.dumps([{"workflow_runs": runs}])
        if path in ("runs/123", "runs/125"):
            return json.dumps(dispatch if path == "runs/123" else current)
        if path.endswith("/jobs?per_page=100"):
            plan = {"name": "complete-plan", "conclusion": "success"}
            jobs = [plan] if "runs/121/" in path else []
            return json.dumps({"jobs": jobs})
        if path.endswith("/artifacts?per_page=100"):
            artifacts = [(310, "backend-acceptance")] if "runs/123/" in path else [
                (1000 + i, f"backend-acceptance-shard-{i}-1") for i in range(SHARDS)
            ]
            return json.dumps([{"artifacts": [
                {"id": key, "name": name, "expired": False} for key, name in artifacts
            ]}])
        assert binary and path.endswith("/zip")
        key = int(path.split("/")[1])
        cases = ({NAME: "failure", NAME + "[remove]": "passed"} if key == 310 else
                 {NAME + "[remove]": "passed"} if key == 1000 else {f"{NAME}[{key}]": "passed"})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("phase-0.xml", _xml(cases))
            if key != 310:
                zipped.writestr("pytest-exit", "0")
        return archive.getvalue()

    reports = ci_ledger.GitHubReports(tmp_path, REPO, gh)
    current_attempts = [ci_ledger.Results(passed={removed})]
    history = reports.candidate_history(TODAY, 125, current_attempts, entries, lambda _: {})
    equivalent = [
        ci_ledger.RunResult(TODAY, set(), {removed}),
        ci_ledger.RunResult(date(2026, 1, 14), set(), {removed}),
        ci_ledger.RunResult(date(2026, 1, 13), set(), {removed, *(
            f"{NODE}[{1000 + i}]" for i in range(1, SHARDS)
        )}),
    ]
    assert history == equivalent
    assert ci_ledger.candidates(history, entries, TODAY) == ([], [removed])
    proposed = ci_ledger.parse_ledger(ENTRY)
    assert not ci_ledger.check_ledger(
        {}, proposed, [ci_ledger.LEDGER], TODAY, reports.failed_on_master,
    )


@pytest.mark.parametrize("unavailable", [None, "jobs", "zip"])
def test_candidate_history_skips_older_single_attempt_lookups(tmp_path, unavailable):
    runs = {
        day: _master_run(
            id=day, created_at=f"2026-01-{day:02}T00:00:00Z", head_sha=f"{day:040x}",
            run_attempt=2 if day in (10, 11) else 1,
        )
        for day in range(10, 16)
    }
    jobs_requested = []

    def gh(repo, command, endpoint, *flags, binary=False):
        assert repo == tmp_path and command == "api"
        path, _, query = endpoint.removeprefix(f"repos/{REPO}/actions/").partition("?")
        if path.startswith("workflows/"):
            assert query.startswith("branch=master&created=") and "--slurp" in flags
            listed = list(runs.values()) if path == "workflows/ci.yml/runs" else []
            return json.dumps([{"workflow_runs": listed}])
        if path == "runs/15":
            return json.dumps(runs[15])
        resource, raw_id, action = path.split("/")
        run_id = int(raw_id)
        if resource == "runs" and action == "jobs":
            jobs_requested.append(run_id)
            if run_id == 11 and unavailable == "jobs":
                raise RuntimeError("jobs temporarily unavailable")
            return json.dumps({"jobs": []})
        if resource == "runs" and action == "artifacts":
            return json.dumps([{"artifacts": [
                {"id": run_id, "name": "backend-acceptance", "expired": False},
            ]}])
        assert resource == "artifacts" and action == "zip" and binary
        if run_id == 11 and unavailable == "zip":
            raise RuntimeError("artifact temporarily unavailable")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("phase-0.xml", _xml({NAME: "passed"}))
        return archive.getvalue()

    reports = ci_ledger.GitHubReports(tmp_path, REPO, gh)
    history = reports.candidate_history(
        TODAY, 15, [ci_ledger.Results(passed={NODE})], {}, lambda _: {},
    )
    assert jobs_requested == [14, 13, 11, 10]
    assert [(result.day.day, result.passed) for result in history] == [
        (15, {NODE}), (14, {NODE}), (13, {NODE}),
        (11, set() if unavailable else {NODE}), (10, {NODE}),
    ]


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


def test_escape_report_marks_only_failures_the_selection_skipped():
    failed = [
        "tests/unit/test_a.py::test_one",
        "tests/unit/test_b.py::test_two",
        "tests/architecture/test_meta.py::test_three",
    ]
    selected = ["tests/unit/test_b.py", "tests/architecture"]
    lines = ci_plan.escape_lines(failed, selected)
    report = "\n".join(lines)
    assert "escapes (red, not selected): 1" in report
    assert "`tests/unit/test_a.py::test_one` — ESCAPED" in report
    assert "`tests/unit/test_b.py::test_two` — selected" in report
    assert "`tests/architecture/test_meta.py::test_three` — selected" in report
    # positive control: a selected-all run escapes nothing
    all_lines = ci_plan.escape_lines(failed, "ALL")
    assert "escapes (red, not selected): 0" in "\n".join(all_lines)


AFFECTED_FILES = (FILE, "tests/unit/test_gadget.py", "tests/unit/test_gizmo.py")


def affected_plan(root, files=AFFECTED_FILES, **changes):
    """Write a plan with one file per shard where `ci_plan verify affected` reads it."""
    plan = {
        "base": "a" * 40, "head": "b" * 40, "release": False, "changed": ["nora/widget.py"],
        "selection": sorted(files), "cause": None, "suite_files": 10,
        "suite_seconds": 100.0, "selected_seconds": 30.0, "durations": None,
        "seconds": dict.fromkeys(files, 10.0), "unrecorded": [],
        "shards": [[file] for file in files], **changes,
    }
    (root / "affected-selection").mkdir(exist_ok=True)
    (root / "affected-selection/plan.json").write_text(json.dumps(plan))
    return plan


def shard_report(root, shard, attempt, outcomes, *, file=None, deselected=(), line=18):
    """One affected shard's uploaded report: JUnit, inventory and pytest's exit."""
    file = file or AFFECTED_FILES[shard]
    directory = root / "backend-reports" / f"backend-acceptance-shard-{shard}-{attempt}"
    directory.mkdir(parents=True)
    (directory / "phase-0.xml").write_bytes(_xml(outcomes, file, line))
    inventory = {"planned": [file, *deselected], "deselected": list(deselected)}
    (directory / ci_ledger.INVENTORY).write_text(json.dumps(inventory))
    (directory / "pytest-exit").write_text(str(int("failure" in outcomes.values())))
    return directory


def affected_ledger(root, text=ENTRY):
    (root / "tests").mkdir(exist_ok=True)
    (root / ci_ledger.LEDGER).write_text(text)


def _green_shards(root, attempt=1, shards=(1, 2)):
    for shard in shards:
        shard_report(root, shard, attempt, {"test_ok": "passed"})


FLAKY = ENTRY.replace('kind = "red"', 'kind = "flaky"')
_AFFECTED_CASES = {
    # name: (ledger, reports as (shard, attempt, outcome of NAME), needs, verdict, line)
    "covered": (ENTRY, [(0, 1, "failure")], {}, True, f"- covered: {NODE!r}"),
    "rerun-noise": ("", [(0, 1, "failure"), (0, 2, "passed")], {}, True, f"- noise: {NODE!r}"),
    "flaky-noise": (FLAKY, [(0, 1, "failure"), (0, 2, "passed")], {}, True, f"- noise: {NODE!r}"),
    "uncovered": ("", [(0, 1, "failure")], {}, False, f"- red: {NODE!r} (shard 0)"),
    "flaky-again": (FLAKY, [(0, 1, "failure"), (0, 2, "failure")], {}, False, "Verdict: red"),
    "missing": (ENTRY, [], {"affected-shard": "success"}, False,
                "missing shard report evidence (shards 0)"),
    "cancelled": (ENTRY, [(0, 1, "passed")], {"affected-shard": "cancelled"}, False,
                  "Cause: the shard job was cancelled"),
    # A shard job that failed or timed out before its upload left no report.
    "timed-out": (ENTRY, [], {"affected-shard": "failure"}, False,
                  "missing shard report evidence (shards 0)"),
    "failed-plan": (ENTRY, [(0, 1, "passed")], {"affected-plan": "failure"}, False,
                    "Cause: the plan job did not succeed"),
}


@pytest.mark.parametrize("case", list(_AFFECTED_CASES))
def test_affected_verdict_reads_the_planned_shards_against_the_ledger(tmp_path, case):
    from scripts import ci_affected

    ledger, reports, results, green, line = _AFFECTED_CASES[case]
    affected_plan(tmp_path)
    affected_ledger(tmp_path, ledger)
    for shard, attempt, outcome in reports:
        shard_report(tmp_path, shard, attempt, {NAME: outcome})
    _green_shards(tmp_path)
    needs = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "failure"}}
    for job, result in results.items():
        needs[job]["result"] = result
    attempt = max((attempt for _, attempt, _ in reports), default=1)
    verdict, lines = ci_affected.judge(tmp_path, needs, attempt)
    assert verdict is green
    assert line in "\n".join(lines)
    unavailable = "Verdict: unavailable" in lines
    assert unavailable is (not green and case not in ("uncovered", "flaky-again")), lines


def test_affected_verdict_with_no_planned_shard_is_green_only_when_the_job_skipped(tmp_path):
    from scripts import ci_affected

    affected_plan(tmp_path, files=())
    affected_ledger(tmp_path)
    needs = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "skipped"}}
    assert ci_affected.judge(tmp_path, needs, 1)[0]
    needs["affected-shard"]["result"] = "success"
    green, lines = ci_affected.judge(tmp_path, needs, 1)
    assert not green and "Verdict: unavailable" in lines


def test_affected_verdict_refuses_a_report_that_omits_a_planned_file(tmp_path):
    from scripts import ci_affected

    affected_plan(tmp_path, files=(FILE, "tests/unit/test_gadget.py"))
    affected_ledger(tmp_path)
    shard_report(tmp_path, 0, 1, {NAME: "passed"})
    gadget = shard_report(tmp_path, 1, 1, {"test_ok": "passed"})
    inventory = {"planned": ["tests/unit/test_gadget.py"], "deselected": []}
    (gadget / "phase-0.xml").write_bytes(_xml({"test_ok": "passed"}, "tests/unit/test_gizmo.py"))
    (gadget / ci_ledger.INVENTORY).write_text(json.dumps(inventory))
    needs = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "success"}}
    green, lines = ci_affected.judge(tmp_path, needs, 1)
    assert not green and "Verdict: unavailable" in lines
    assert "outside its plan" in lines[-1]
    (gadget / "phase-0.xml").write_bytes(_xml({}, "tests/unit/test_gadget.py"))
    green, lines = ci_affected.judge(tmp_path, needs, 1)
    assert not green and lines[-1] == (
        "Cause: shard report omits planned files: tests/unit/test_gadget.py")
    inventory["deselected"] = ["tests/unit/test_gadget.py"]
    (gadget / ci_ledger.INVENTORY).write_text(json.dumps(inventory))
    assert ci_affected.judge(tmp_path, needs, 1)[0]


def test_affected_verdict_refuses_a_report_for_files_its_shard_was_not_planned(tmp_path):
    from scripts import ci_affected

    affected_plan(tmp_path)
    affected_ledger(tmp_path)
    shard_report(tmp_path, 0, 1, {NAME: "passed"})
    shard_report(tmp_path, 1, 1, {"test_ok": "passed"}, file=AFFECTED_FILES[2])
    shard_report(tmp_path, 2, 1, {"test_ok": "passed"})
    needs = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "success"}}
    green, lines = ci_affected.judge(tmp_path, needs, 1)
    assert not green and "Verdict: unavailable" in lines
    assert lines[-1] == ("Cause: report backend-acceptance-shard-1-1 does not list the files "
                         "planned for it")


def test_verify_affected_writes_its_report_and_fails_the_check(tmp_path, monkeypatch, capsys):
    affected_plan(tmp_path)
    affected_ledger(tmp_path, "")
    shard_report(tmp_path, 0, 1, {NAME: "failure"})
    _green_shards(tmp_path)
    needs = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "failure"}}
    summary = tmp_path / "summary.md"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "affected"])
    assert ci_plan.main() == 1
    assert "Verdict: red" in summary.read_text() and "Verdict: red" in capsys.readouterr().out
    shard_report(tmp_path, 0, 2, {NAME: "passed"})
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert ci_plan.main() == 0


def test_a_twelve_shard_complete_run_still_reads_every_shard(tmp_path):
    from scripts.ci_shards import SHARDS

    reports = tmp_path / "backend-reports"
    for index in range(SHARDS):
        shard = reports / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        (shard / "phase-0.xml").write_bytes(_xml({f"{NAME}[{index}]": "passed"}))
        (shard / "pytest-exit").write_text("0")
    attempts = ci_ledger.downloaded_attempts(reports, 1, sharded=True)
    assert len(attempts) == 1 and len(attempts[0].passed) == SHARDS
    with pytest.raises(ValueError, match="missing shard report evidence"):
        ci_ledger.downloaded_attempts(reports, 1, sharded=True, count=SHARDS + 1)


def _budget_run(tmp_path, monkeypatch, *, baseline, current, previous, durations=None):
    """A green complete master run whose budget report reads the given cost records."""
    from scripts import test_budget
    from scripts.ci_shards import SHARDS
    from tests.unit.test_test_budget import GitHub, _published, _run

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    workflow = tmp_path / test_budget.WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_text(f"path: {test_budget.COSTS}\n")
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "publishes costs")
    head = git("rev-parse", "HEAD")
    for index in range(SHARDS):
        shard = tmp_path / "backend-reports" / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        (shard / "phase-0.xml").write_bytes(_xml({f"{NAME}[{index}]": "passed"}))
        (shard / "pytest-exit").write_text("0")
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("")
    if baseline is not None:
        (tmp_path / test_budget.BASELINE).write_text(json.dumps(baseline))
    record = tmp_path / test_budget.ARTIFACT
    record.mkdir()
    if current is not None:
        (record / test_budget.COSTS).write_text(json.dumps(current))
    (record / test_budget.DURATIONS).write_text(json.dumps(durations or {}))
    this = _run(60, "10:00", head_sha=head)
    github = GitHub(this, [this, _run(59, "09:00", head_sha=head)],
                    {59: _published(previous)})
    monkeypatch.setattr(ci_plan.testmon_record, "_gh", github)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_RUN_ID", "60")
    monkeypatch.setenv("COMPLETE_PUSH", "true")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "complete"])
    needs = {job: {"result": "success"}
             for job in ("classify", "complete-plan", "complete-shard", "complete-record")}
    needs["complete-record"]["outputs"] = {"attempt": "1"}
    monkeypatch.setenv("NEEDS", json.dumps(needs))


BUDGETED = "tests/unit/test_widget.py::test_widget"
EMPTY = {"tests": {}, "files": {}}
LISTED = {"tests": {BUDGETED: {"reason": "costly"}}, "files": {}}


@pytest.mark.parametrize(("baseline", "current", "previous", "verdict", "line"), [
    (EMPTY, 0.9, 0.9, 1, "Violation: 1"),
    (LISTED, 0.9, 0.9, 0, "Baselined: 1"),
    (EMPTY, 0.9, 0.1, 0, "New: 1"),
    (LISTED, 0.1, 0.1, 0, "Removable: 1"),
    (None, 0.9, 0.9, 0, "Violation: 1"),
    (EMPTY, None, 0.9, 1, "Unavailable: this run's cost record"),
])
def test_complete_verdict_fails_only_on_a_budget_violation_with_a_baseline(
    tmp_path, monkeypatch, capsys, baseline, current, previous, verdict, line,
):
    _budget_run(tmp_path, monkeypatch, baseline=baseline,
                current=None if current is None else {BUDGETED: current},
                previous={BUDGETED: previous})
    assert ci_plan.main() == verdict
    output = capsys.readouterr().out
    assert "Verdict: green" in output
    assert "### Test cost budget" in output
    assert line in output
    if current is not None:
        assert "Previous record: run 59" in output
        assert f"Budget verdict: {'red' if verdict else 'green'}" in output


def test_complete_verdict_lists_exactly_the_twenty_costliest_files(tmp_path, monkeypatch, capsys):
    durations = {f"tests/architecture/test_{index:02}.py": float(index) for index in range(25)}
    _budget_run(tmp_path, monkeypatch, baseline=None, current={}, previous={},
                durations=durations)
    assert ci_plan.main() == 0
    output = capsys.readouterr().out.splitlines()
    start = output.index("Costliest test files:") + 1
    assert output[start:] == [
        f"- tests/architecture/test_{index:02}.py: {index}.00 s" for index in range(24, 4, -1)
    ]
