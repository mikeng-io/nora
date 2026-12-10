"""The named CI entry point admits only bounded, evidenced test selections."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs
from zipfile import ZipFile

import pytest

from scripts import ci_ledger, ci_named

TEST_FILE = "tests/test_named_example.py"
BEFORE = f"{TEST_FILE}::test_a"
FAILED = f"{TEST_FILE}::test_b"
UNSEEN = f"{TEST_FILE}::test_c"
OTHER_FILE = "tests/test_unseen.py"
BRANCH = "ci/named-example"
REPO = "org/example"
NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


@pytest.fixture
def checkout(tmp_path):
    (tmp_path / "tests").mkdir()
    for file in (TEST_FILE, OTHER_FILE):
        (tmp_path / file).touch()
    return tmp_path


def _report(*, outcome="failed", order=2):
    problem = "<failure>generated failure</failure>" if outcome == "failed" else ""
    return f"""
    <testsuite tests="3" failures="{int(bool(problem))}" errors="0">
      <testcase file="{TEST_FILE}" name="test_b">
        <properties>
          <property name="nora_worker" value="gw1"/>
          <property name="nora_worker_order" value="{order}"/>
        </properties>
        {problem}
      </testcase>
      <testcase file="{TEST_FILE}" name="test_c">
        <properties>
          <property name="nora_worker" value="gw0"/>
          <property name="nora_worker_order" value="1"/>
        </properties>
      </testcase>
      <testcase file="{TEST_FILE}" name="test_a">
        <properties>
          <property name="nora_worker" value="gw1"/>
          <property name="nora_worker_order" value="1"/>
        </properties>
      </testcase>
    </testsuite>
    """.encode()


def _history(
    checkout, *, branch=BRANCH, now=NOW, run_changes=None, source=ci_ledger.CI_WORKFLOW,
    artifact="backend-acceptance-1", member="backend-results/phase-0.xml",
):
    run = {
        "id": 17, "path": source, "event": "pull_request",
        "head_branch": branch, "status": "completed", "conclusion": "failure",
        "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
        "created_at": (now - timedelta(days=1)).isoformat(), "run_attempt": 1,
        **(run_changes or {}),
    }
    archive = io.BytesIO()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(member, _report())

    def api(repo, command, endpoint, *flags, binary=False):
        assert repo == checkout and command == "api"
        path, _, query = endpoint.partition("?")
        if "/workflows/" in path:
            assert flags == ("--paginate", "--slurp")
            runs = [run] if (path.endswith(f"/workflows/{Path(source).name}/runs")
                             and parse_qs(query)["branch"] == [branch]) else []
            return json.dumps([{"workflow_runs": runs}])
        if path.endswith("/runs/17/artifacts"):
            return json.dumps([{"artifacts": [
                {"id": 31, "name": artifact, "expired": False},
            ]}])
        assert path.endswith("/artifacts/31/zip") and binary
        return archive.getvalue()

    return ci_named.HostedReports(checkout, REPO, api).failures(BRANCH, now)


@pytest.mark.parametrize(("target", "context", "expected"), [
    (FAILED, "node", (FAILED,)),
    (TEST_FILE, "node", (TEST_FILE,)),
    (FAILED, "file", (TEST_FILE,)),
])
def test_named_accepts_the_failed_id_and_its_file(checkout, target, context, expected):
    selection = ci_named.request(checkout, f"\t{target}\n", "50", context, "off")
    assert selection.repeat == 50
    assert ci_named.select(checkout, selection, _history(checkout)) == [
        ci_named.Group(expected, 17),
    ]


@pytest.mark.parametrize(("target", "repeat", "message"), [
    ("tests", "1", "Expected a test file"),
    (" ".join([FAILED] * 51), "1", "whitespace-separated"),
    (FAILED, "51", "Expected repeat"),
    (f"{TEST_FILE}::", "1", "Expected a test file"),
])
def test_named_rejects_unbounded_or_invalid_targets_before_admission(
    checkout, target, repeat, message,
):
    with pytest.raises(ValueError, match=message):
        ci_named.request(checkout, target, repeat, "node", "off")


@pytest.mark.parametrize("target", [UNSEEN, OTHER_FILE, BEFORE])
def test_named_rejects_ids_and_files_without_a_hosted_failure(checkout, target):
    selection = ci_named.request(checkout, target, "1", "node", "off")
    with pytest.raises(ValueError, match="No eligible hosted failure"):
        ci_named.select(checkout, selection, _history(checkout))


@pytest.mark.parametrize("run_changes", [
    {"head_branch": "other"},
    {"created_at": (NOW - timedelta(days=30, seconds=1)).isoformat()},
    {"head_repository": {"full_name": "fork/example"}},
    {"repository": {"full_name": "elsewhere/example"}},
    {"path": ".github/workflows/other.yml"},
    {"conclusion": "cancelled"},
])
def test_named_refuses_foreign_stale_and_incomplete_reports(checkout, run_changes):
    selection = ci_named.request(checkout, FAILED, "1", "node", "off")
    with pytest.raises(ValueError, match="No eligible hosted failure"):
        ci_named.select(checkout, selection, _history(checkout, run_changes=run_changes))


def test_named_refuses_a_pull_request_run_as_master_evidence(checkout):
    selection = ci_named.request(checkout, FAILED, "1", "node", "off")
    master_pr = _history(checkout, branch="master", run_changes={"event": "pull_request"})
    with pytest.raises(ValueError, match="No eligible hosted failure"):
        ci_named.select(checkout, selection, master_pr)


def test_named_can_admit_a_master_failure_or_a_known_red_entry(checkout):
    selection = ci_named.request(checkout, FAILED, "1", "node", "off")
    master = _history(checkout, branch="master", run_changes={"event": "push"})
    assert ci_named.select(checkout, selection, master) == [
        ci_named.Group((FAILED,), 17),
    ]
    (checkout / ci_ledger.LEDGER).write_text(f"""
[entries."{FAILED}"]
kind = "red"
signatures = ["AssertionError {TEST_FILE}:1"]
cause = "Generated test failure"
owner = "https://github.com/org/example/issues/1"
added = 2026-12-04
expires = 2026-12-07
source_run = 17
""")
    assert ci_named.select(checkout, selection, iter(())) == [
        ci_named.Group((FAILED,), None),
    ]


def test_named_reads_complete_workflow_master_failures(checkout):
    selection = ci_named.request(checkout, FAILED, "1", "node", "off")
    master = _history(
        checkout, branch="master", run_changes={"event": "schedule"},
        source=ci_ledger.COMPLETE_WORKFLOW,
    )
    assert ci_named.select(checkout, selection, master) == [ci_named.Group((FAILED,), 17)]


def test_named_worker_uses_only_that_workers_prefix_in_recorded_order(checkout):
    selection = ci_named.request(checkout, FAILED, "1", "worker", "off")
    assert ci_named.select(checkout, selection, _history(checkout)) == [
        ci_named.Group((BEFORE, FAILED), 17),
    ]
    broken = iter([(17, ci_ledger.junit_cases(_report(order=3)))])
    with pytest.raises(ValueError, match="recorded worker order"):
        ci_named.select(checkout, selection, broken)


@pytest.mark.parametrize("stress", ["off", "on"])
def test_named_reports_each_repeat_and_applies_fixed_load_only_when_requested(
    checkout, monkeypatch, stress,
):
    selection = ci_named.request(checkout, FAILED, "2", "worker", stress)
    group = ci_named.Group((BEFORE, FAILED), 17)
    output = checkout / "report"
    loads = []
    completed = []

    class Load:
        def __init__(self, args, *, stdout):
            assert args == ["yes"] and stdout == ci_named.subprocess.DEVNULL
            self.stopped = False
            loads.append(self)

        def kill(self):
            self.stopped = True

        def wait(self):
            assert self.stopped

    def run(command, *, check):
        assert command[1:3] == ["-m", "scripts.pytest_gate"] and not check
        report = Path(command[command.index("--junit-dir") + 1])
        targets = Path(command[command.index("--replay") + 1]).read_text().splitlines()
        assert targets == [BEFORE, FAILED]
        outcome = "failed" if completed else "passed"
        (report / "phase-0.xml").write_bytes(_report(outcome=outcome))
        completed.append(outcome)
        return ci_named.subprocess.CompletedProcess(command, int(outcome == "failed"))

    monkeypatch.setattr(ci_named.subprocess, "Popen", Load)
    monkeypatch.setattr(ci_named.subprocess, "run", run)
    assert ci_named.replay(selection, [group], output) == 1
    assert completed == ["passed", "failed"]
    result = json.loads((output / "report.json").read_text())
    assert result["stress"] == stress
    assert [row["repeat"] for row in result["repeats"]] == [1, 2]
    assert [row["groups"][0]["outcomes"][FAILED] for row in result["repeats"]] == completed
    assert len(loads) == (4 if stress == "on" else 0) and all(load.stopped for load in loads)


@pytest.mark.parametrize(("run_branch", "admitted"), [(BRANCH, True), ("other", False)],
                         ids=["this-branch", "another-branch"])
def test_named_admits_a_failure_from_this_branchs_affected_run_only(
    checkout, run_branch, admitted,
):
    selection = ci_named.request(checkout, FAILED, "1", "node", "off")
    history = _history(
        checkout, source=ci_ledger.AFFECTED_WORKFLOW, run_changes={"head_branch": run_branch},
        artifact="backend-acceptance-shard-2-1", member="phase-0.xml",
    )
    if admitted:
        assert ci_named.select(checkout, selection, history) == [ci_named.Group((FAILED,), 17)]
    else:
        with pytest.raises(ValueError, match="No eligible hosted failure"):
            ci_named.select(checkout, selection, history)
