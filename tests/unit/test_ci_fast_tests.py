"""The automatic level selects exact recorded IDs and reports the evidence."""

import io
import json
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from scripts import ci_fast_tests, ci_ledger, pytest_gate, testmon_record

_REPO = "example/nora"
_ROOT = Path(__file__).resolve().parents[2]
_UNIT = "tests/unit/test_examples.py"
_GUARD = f"{ci_fast_tests.PLUMBING_GUARDS[0]}::test_guard"


def _run(run_id, created="2026-12-01T12:00:00Z", **overrides):
    return {
        "id": run_id, "path": ci_ledger.COMPLETE_WORKFLOW, "created_at": created,
        "head_sha": "a" * 40, "head_branch": "master", "event": "push",
        "status": "completed", "conclusion": "failure",
        "head_repository": {"full_name": _REPO}, "repository": {"full_name": _REPO},
        **overrides,
    }


class _GitHub:
    def __init__(self, runs, records, failure=None):
        self.runs = runs
        self.records = records
        self.failure = failure
        self.created_filter = []

    def gh(self, repo, subcommand, path, *options, binary=False):
        assert subcommand == "api" and path.startswith(f"repos/{_REPO}/actions/")
        endpoint = path.removeprefix(f"repos/{_REPO}/actions/")
        resource, _, query = endpoint.partition("?")
        if resource == "workflows/complete.yml/runs":
            assert options == ("--paginate", "--slurp")
            params = parse_qs(query)
            assert params["branch"] == ["master"] and params["status"] == ["completed"]
            self.created_filter = params.get("created", [])
            if self.failure == "listing":
                raise RuntimeError("run listing failed")
            return json.dumps([{"workflow_runs": self.runs}])

        parts = endpoint.split("/")
        run_id = int(parts[1])
        if parts == ["runs", str(run_id), "artifacts?per_page=100"]:
            assert options == ("--paginate", "--slurp")
            artifacts = [{
                "id": run_id, "name": "complete-durations", "expired": False,
                "workflow_run": {"id": run_id, "head_sha": "a" * 40},
            }] if run_id in self.records else []
            return json.dumps([{"artifacts": artifacts}])
        if parts == ["runs", str(run_id), "jobs?per_page=100"]:
            return json.dumps({"jobs": [{"name": "complete-plan", "conclusion": "success"}]})
        if parts == ["artifacts", str(run_id), "zip"] and binary:
            if self.failure == "download":
                raise RuntimeError("artifact download failed")
            data = self.records[run_id]
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as bundle:
                if data is not None:
                    bundle.writestr("fast-class.json", data)
                bundle.writestr("test-durations.json", "{}")
            return buffer.getvalue()
        raise AssertionError(f"Unexpected API request: {path}")


def _reports(tmp_path, monkeypatch, github):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(testmon_record, "_gh", github.gh)
    return ci_ledger.GitHubReports(tmp_path, _REPO)


def test_newest_qualifying_run_wins_over_an_older_rerun(tmp_path, monkeypatch):
    fast = f"{_UNIT}::test_a"
    runs = [
        _run(1, "2026-12-01T11:00:00Z", run_attempt=2, updated_at="2026-12-02T00:00:00Z"),
        _run(2),
        _run(3, event="workflow_dispatch"),
        _run(4, "2026-12-01T13:00:00Z", event="pull_request"),
        _run(5, "2026-12-01T14:00:00Z", head_repository={"full_name": "example/fork"}),
        _run(6, "2026-12-01T15:00:00Z"),
        _run(7, "2026-12-01T16:00:00Z"),
    ]
    valid = json.dumps({"fast": [fast], "recorded": [fast]})
    records = dict.fromkeys(range(1, 7), valid)
    records[6] = None
    github = _GitHub(runs, records)
    reports = _reports(tmp_path, monkeypatch, github)
    monkeypatch.setattr(ci_fast_tests, "date", SimpleNamespace(today=lambda: date(2026, 12, 7)))

    run_id, revision, result = ci_fast_tests._fetch_record(reports)

    assert revision == "a" * 40

    assert run_id == 3
    assert github.created_filter == [">=2026-11-06"]
    assert result == ci_fast_tests.FastClass({fast}, {fast})


@pytest.mark.parametrize(
    ("failure", "data", "reason"),
    [
        ("listing", "{}", "run listing failed"),
        ("download", "{}", "artifact download failed"),
        (None, "not json", "Expecting value"),
        (None, None, "no qualifying master complete run published fast-class.json"),
        pytest.param(
            None,
            json.dumps({"fast": [], "recorded": [f"{_UNIT}::test_slow"]}),
            "record has no fast unit or domain test IDs",
            id="empty-fast",
        ),
        pytest.param(
            None,
            json.dumps({"fast": [_GUARD], "recorded": [_GUARD, f"{_UNIT}::test_slow"]}),
            "record has no fast unit or domain test IDs",
            id="guards-only-fast",
        ),
    ],
)
def test_unavailable_record_fails_before_running_pytest(
    tmp_path, monkeypatch, capsys, failure, data, reason,
):
    reports = _reports(tmp_path, monkeypatch, _GitHub([_run(1)], {1: data}, failure))
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert all(guard in command for guard in ci_fast_tests.PLUMBING_GUARDS)
        directory = Path(command[command.index("--junit-dir") + 1])
        slow = f"{_UNIT}::test_slow"
        _phase(directory, 0, [slow, _GUARD], [slow], [_GUARD])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)

    assert ci_fast_tests.main(reports) == 1
    assert f"Fast-class record unavailable: {reason}" in capsys.readouterr().err
    assert not commands


def _write_test(root, name, source):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def _actual_nodes(directory):
    return {
        prop.attrib["value"] for path in directory.glob("phase-*.xml")
        for prop in ET.parse(path).iter("property")  # noqa: S314 — generated pytest report
        if prop.get("name") == "nora_node"
    }


def test_gate_runs_exact_fast_and_new_ids_and_full_plumbing_guards(
    tmp_path, monkeypatch, pytestconfig,
):
    guard, *other_guards = ci_fast_tests.PLUMBING_GUARDS
    rejected = "tests/architecture/test_outside.py::test_outside"
    domain = "tests/domain/test_example.py::test_domain"
    fresh = "tests/unit/test_all_slow.py::test_new"
    excluded = "tests/unit/test_all_slow.py::test_old"
    _write_test(tmp_path, "pytest.ini", """[pytest]
addopts = -p scripts.pytest_gate -m 'not network'
markers = network: requires network
""")
    _write_test(tmp_path, _UNIT, """import os

import pytest

def test_a():
    pass

def test_a2():
    assert "GH_TOKEN" not in os.environ

class TestSlow:
    def test_same(self):
        pass

class TestFast:
    def test_same(self):
        pass

@pytest.mark.parametrize("value", range(7))
def test_parameter(value):
    pass

@pytest.mark.network
def test_masked():
    pass
""")
    _write_test(tmp_path, fresh.split("::")[0], "def test_old(): pass\ndef test_new(): pass\n")
    _write_test(tmp_path, domain.split("::")[0], "def test_domain(): pass\n")
    _write_test(tmp_path, rejected.split("::")[0], "def test_outside(): pass\n")
    _write_test(tmp_path, guard, "def test_slow_guard(): pass\n")
    for other in other_guards:
        _write_test(tmp_path, other, "")
    guard_node = f"{guard}::test_slow_guard"
    fast = {
        f"{_UNIT}::test_a2", f"{_UNIT}::TestFast::test_same", domain,
        *(f"{_UNIT}::test_parameter[{index}]" for index in range(7)),
    }
    record = json.dumps({
        "fast": sorted(fast | {rejected}),
        "recorded": sorted(fast | {rejected, excluded, guard_node,
                                   f"{_UNIT}::test_a", f"{_UNIT}::TestSlow::test_same"}),
    })
    reports = _reports(tmp_path, monkeypatch, _GitHub([_run(1)], {1: record}))
    _, generation = pytestconfig.stash[pytest_gate._LEASE]
    monkeypatch.setenv("_NORA_PYTEST_GENERATION", generation)
    monkeypatch.setenv("PYTHONPATH", str(_ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("GH_TOKEN", "test-token")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    monkeypatch.setattr(ci_fast_tests, "_deleted_ids", lambda *_: set())
    assert ci_fast_tests.main(reports) == 0

    results = tmp_path / "backend-results"
    assert _actual_nodes(results) == fast | {fresh, guard_node}
    assert json.loads((results / "fast-class-report.json").read_bytes()) == {
        "source_run_id": 1, "recorded_fast_ids": 11, "deleted_fast_ids": 0, "collected": 15,
        "unrecorded_run": 1, "slow_deselected": 3,
        "recorded_fast_ids_not_collected": [rejected],
    }
    assert rejected in summary.read_text()


def _phase(directory, index, collected, slow, ran):
    (directory / f"phase-{index}.collection.json").write_text(json.dumps({
        "collected": collected, "slow": slow,
    }))
    suite = ET.Element("testsuite")
    for node in ran:
        properties = ET.SubElement(ET.SubElement(suite, "testcase"), "properties")
        ET.SubElement(properties, "property", name="nora_node", value=node)
    ET.ElementTree(suite).write(directory / f"phase-{index}.xml")


@pytest.mark.parametrize(
    ("first_rc", "expected"), [(0, 0), (5, 5), (1, 1)], ids=["one", "neither", "failed"],
)
def test_an_emptied_phase_requires_execution_in_the_other_phase(
    tmp_path, monkeypatch, first_rc, expected,
):
    first = f"{_UNIT}::test_first"
    timing = "tests/unit/test_engagement_pipeline.py"
    second = f"{timing}::test_second"
    ran = first_rc != 5

    def run(command, env):
        if timing in command:
            _phase(tmp_path, 1, [second], [second], [])
            return 5
        assert _UNIT in command
        _phase(tmp_path, 0, [first], [] if ran else [first], [first] if ran else [])
        return first_rc

    monkeypatch.setattr(pytest_gate, "_run", run)
    monkeypatch.setattr(pytest_gate, "LOCK_PATH", tmp_path / "constructed.lock")
    record = ci_fast_tests.FastClass({first} if ran else set(), {first, second})

    rc = pytest_gate.main([
        "--junit-dir", str(tmp_path), "--fast-class", str(tmp_path / "fast-class.json"),
        _UNIT, timing,
    ])
    verdict = ci_fast_tests._report(tmp_path, 12, record, rc)

    assert verdict == expected
    result = json.loads((tmp_path / "fast-class-report.json").read_bytes())
    assert result["source_run_id"] == 12
    assert result["slow_deselected"] == (1 if ran else 2)


def test_coverage_below_ninety_percent_fails_even_when_selected_tests_pass(tmp_path, capsys):
    fast = {f"{_UNIT}::test_number_{index}" for index in range(9)}
    missing = f"{_UNIT}::test_missing"
    collected = sorted(fast)
    record = ci_fast_tests.FastClass(fast | {missing}, fast | {missing})
    _phase(tmp_path, 0, collected, [], collected)
    assert ci_fast_tests._report(tmp_path, 1, record, 0) == 0

    _phase(tmp_path, 0, collected[:-1], [], collected[:-1])
    assert ci_fast_tests._report(tmp_path, 1, record, 0) == 1
    assert "collected fewer than 90%" in capsys.readouterr().err


@pytest.mark.parametrize("live_collects", [True, False])
def test_only_branch_deletions_leave_the_coverage_denominator(tmp_path, live_collects):
    def git(*args):
        return subprocess.check_output(  # noqa: S603
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=tmp_path, text=True,
        ).strip()

    git("init", "-q")
    removed_file = "tests/unit/test_removed.py"
    kept = f"{_UNIT}::test_kept"
    live = f"{_UNIT}::test_live"
    deleted = {f"{removed_file}::test_old", f"{_UNIT}::test_old"}
    current = "def test_kept(): pass\ndef test_live(): pass\n"
    _write_test(tmp_path, _UNIT, current + "def test_old(): pass\n")
    _write_test(tmp_path, removed_file, "def test_old(): pass\n")
    git("add", "tests")
    git("commit", "-qm", "recorded")
    source = git("rev-parse", "HEAD")
    (tmp_path / removed_file).unlink()
    _write_test(tmp_path, _UNIT, current)
    git("add", "tests")
    git("commit", "-qm", "remove obsolete tests")
    collected = [kept, live] if live_collects else [kept]
    _phase(tmp_path, 0, collected, [], collected)
    fast = {kept, live} | deleted
    verdict = ci_fast_tests._report(
        tmp_path, 12, ci_fast_tests.FastClass(fast, fast), 0, source=source, repo=tmp_path,
    )
    result = json.loads((tmp_path / "fast-class-report.json").read_bytes())
    assert result["deleted_fast_ids"] == 2
    assert result["recorded_fast_ids_not_collected"] == ([] if live_collects else [live])
    assert verdict == (0 if live_collects else 1)
