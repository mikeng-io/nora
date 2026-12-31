"""Backend CI execution, dependency records and workflow validation."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


def _acceptance_source() -> tuple[str, dict]:
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    step = next(s for s in workflow["jobs"]["ory"]["steps"]
                if s.get("name") == "Selected backend acceptance")
    source = step["run"].split("<<'PYTEST'\n", 1)[1].rsplit("PYTEST", 1)[0]
    return source, step


def _acceptance_env(monkeypatch, tmp_path, readers, *, testmon=None,
                    event_name="pull_request", base_sha="b" * 40,
                    record: bool = False):
    """Set every workflow input explicitly, including event and record presence."""
    monkeypatch.setenv("READERS", json.dumps(readers))
    monkeypatch.setenv("EVENT_NAME", event_name)
    monkeypatch.setenv("BASE_SHA", base_sha)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    if testmon is None:
        monkeypatch.delenv("TESTMON", raising=False)
    else:
        monkeypatch.setenv("TESTMON", testmon)
    monkeypatch.chdir(tmp_path)
    if record:
        (tmp_path / ".testmondata").write_bytes(b"record")


def _fake_run(calls, failure, selected_line=None):
    """Record gate calls and return the configured selector result or failure."""
    def run(command, **kwargs):
        if "affected_tests.py" in " ".join(map(str, command)):
            assert kwargs.get("capture_output") is True
            return subprocess.CompletedProcess(
                command, 0, stdout=f"{selected_line}\n")
        assert kwargs.get("check") is True
        calls.append(command)
        if len(calls) - 1 == failure:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)
    return run


@pytest.mark.parametrize("targets", [
    "ALL", ["tests/integration/test_latency.py"],
    ["tests/unit/test_engagement_pipeline.py",
     "tests/integration/test_bridge_queue_telemetry.py"], [],
])
@pytest.mark.parametrize("failure", [None, 0, 1])
def test_timing_contracts_run_without_competing_pytest_workers(
    monkeypatch, tmp_path, targets, failure,
):
    source, _ = _acceptance_source()
    runner = [sys.executable, "-m", "scripts.pytest_gate",
              "--junit-dir", "backend-results"]
    expected = ([runner] if targets == "ALL"
                else [[*runner, *targets]] if targets else [])
    calls = []
    _acceptance_env(monkeypatch, tmp_path, targets)
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, failure))
    if failure is not None and failure < len(expected):
        with pytest.raises(subprocess.CalledProcessError):
            exec(compile(source, ".github/workflows/ci.yml", "exec"), {})  # noqa: S102 — trusted repo workflow
        assert calls == expected[:failure + 1]
    else:
        exec(compile(source, ".github/workflows/ci.yml", "exec"), {})  # noqa: S102 — trusted repo workflow
        assert calls == expected


def test_acceptance_script_without_a_record_resolves_to_all(
    monkeypatch, tmp_path,
):
    """The complete-acceptance helper fails broad without a record."""
    source, _ = _acceptance_source()
    calls = []
    _acceptance_env(monkeypatch, tmp_path, ["tests/test_docs.py"],
                    testmon="true", record=False)
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, None))
    exec(compile(source, ".github/workflows/ci.yml", "exec"), {})  # noqa: S102
    assert calls == [[sys.executable, "-m", "scripts.pytest_gate",
                      "--junit-dir", "backend-results"]]


def test_acceptance_script_with_a_record_uses_the_resolved_selection(
    monkeypatch, tmp_path,
):
    """The step resolves the real selector's line with the record present."""
    source, _ = _acceptance_source()
    calls = []
    _acceptance_env(monkeypatch, tmp_path, ["docs-reader"],
                    testmon="true", record=True)
    monkeypatch.setattr(
        subprocess, "run",
        _fake_run(calls, None, selected_line="tests/test_docs.py"))
    exec(compile(source, ".github/workflows/ci.yml", "exec"), {})  # noqa: S102
    assert calls == [[sys.executable, "-m", "scripts.pytest_gate",
                      "--junit-dir", "backend-results", "tests/test_docs.py"]]


def test_manual_dispatch_records_complete_acceptance(monkeypatch, tmp_path):
    """The manually selected acceptance step records the complete suite."""
    source, _ = _acceptance_source()
    calls = []
    _acceptance_env(monkeypatch, tmp_path, "ALL", event_name="workflow_dispatch")
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, None))
    exec(compile(source, ".github/workflows/ci.yml", "exec"), {})  # noqa: S102
    assert calls == [[sys.executable, "-m", "scripts.pytest_gate",
                      "--junit-dir", "backend-results", "--testmon"]]


@pytest.mark.parametrize("code", [0, 1, 2])
def test_manual_backend_defers_only_pytest_test_failures_to_the_checks_job(
    monkeypatch, tmp_path, code,
):
    source, _ = _acceptance_source()
    _acceptance_env(monkeypatch, tmp_path, "ALL", event_name="workflow_dispatch")
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")

    def run(command, *, check):
        assert command[-1] == "--testmon" and check
        if code:
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(subprocess, "run", run)
    compiled = compile(source, ".github/workflows/ci.yml", "exec")
    if code == 2:
        with pytest.raises(subprocess.CalledProcessError) as failure:
            exec(compiled, {})  # noqa: S102 — trusted repo workflow
        assert failure.value.returncode == code
    else:
        exec(compiled, {})  # noqa: S102 — trusted repo workflow
    assert (tmp_path / "backend-results" / "pytest-exit").read_text() == str(code)
    assert output.read_text().splitlines() == ["attempt=2", f"pytest_exit={code}"]


def test_full_backend_replaces_the_nonblocking_measurement():
    root = Path(__file__).resolve().parents[2]
    jobs = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())["jobs"]
    assert "suite-timing" not in jobs
    assert "contracts" in jobs["checks"]["needs"]
    assert jobs["contracts"]["env"]["NORA_TEST_MAX_WORKERS"] == "4"
    fixed = next(step for step in jobs["contracts"]["steps"]
                 if step.get("name") == "Architecture and documentation contracts")
    assert "needs.classify.outputs.readers != '\"ALL\"'" in fixed["if"]
    steps = jobs["ory"]["steps"]
    upload = next(
        step for step in steps
        if step.get("uses", "").startswith("actions/upload-artifact@")
        and "backend-results/*" in step["with"]["path"]
    )
    assert upload["if"] == "${{ !cancelled() }}"
    publishers = [
        (job, step["with"])
        for job, definition in _workflow_jobs("complete.yml").items()
        for step in definition["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
        and step["with"]["path"] == ".testmondata"
    ]
    assert publishers == [("complete-record", {
        "name": "${{ steps.merge.outputs.name }}",
        "path": ".testmondata",
        "retention-days": 30,
        "overwrite": True,
        "include-hidden-files": True,
        "if-no-files-found": "error",
    })]


def test_automatic_backend_is_bounded_and_full_acceptance_is_manual():
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / '.github/workflows/ci.yml').read_text())
    steps = workflow['jobs']['contracts']['steps']
    _, full = _acceptance_source()
    fast = next(s for s in steps if s.get('name') == 'Fast backend baseline')
    assert full['if'] == "github.event_name == 'workflow_dispatch'"
    text_only = "needs.classify.outputs.text_only"
    assert fast['if'] == f"github.event_name != 'workflow_dispatch' && {text_only} != 'true'"
    text = next(s for s in steps if s.get('name') == 'Text checks')
    assert text['if'] == f"{text_only} == 'true'"
    assert text['run'] == 'uv run python -m scripts.ci_fast_tests text'
    assert fast['run'] == 'uv run python -m scripts.ci_fast_tests'
    assert fast['env'] == {"GH_TOKEN": "${{ github.token }}"}
    upload = next(
        step for step in steps if step.get("name") == "Upload fast backend baseline results"
    )
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"] == {
        "name": "fast-backend-baseline-${{ github.run_attempt }}",
        "path": "backend-results/",
    }
    assert not any(s.get('run') == 'uv run python -m scripts.ci_plan release' for s in steps)
    assert workflow['jobs']['contracts']['timeout-minutes'] == 7
    # A failed first download is made good by the second, which has no such leave.
    assert [s.get('id') for s in steps if s.get('continue-on-error', False)] == ['checkout']


def test_graph_reader_comparison_has_its_own_pull_request_budget():
    root = Path(__file__).resolve().parents[2]
    jobs = yaml.safe_load((root / '.github/workflows/ci.yml').read_text())['jobs']
    contracts = jobs['contracts']
    comparison = jobs['graph-reader-pins']
    assert comparison['needs'] == contracts['needs'] == 'classify'
    assert comparison['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert comparison['env'] == contracts['env']
    assert comparison['timeout-minutes'] == 5
    assert comparison['if'] == (
        "${{ !cancelled() && inputs.level != 'named' && github.event_name == 'pull_request' && "
        "(needs.classify.result != 'success' || "
        "fromJSON(needs.classify.outputs.plan)['graph-reader-pins']) }}"
    )
    step_name = 'Compare graph reader pins with the PR base'
    assert comparison['steps'][-1]['name'] == step_name
    assert comparison['steps'][-1]['env'] == {
        'BASE_SHA': '${{ github.event.pull_request.base.sha }}',
    }
    assert not any(step.get('name') == step_name for step in contracts['steps'])


def _workflow_jobs(workflow="ci.yml"):
    root = Path(__file__).resolve().parents[2]
    return yaml.safe_load((root / ".github/workflows" / workflow).read_text())["jobs"]


def test_every_pr_runs_the_read_only_ledger_check_in_contracts():
    contracts = _workflow_jobs()["contracts"]
    ledger = next(
        step for step in contracts["steps"] if step.get("name") == "Check the known-red ledger"
    )
    assert ledger["if"] == "github.event_name == 'pull_request'"
    assert ledger["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "GH_TOKEN": "${{ github.token }}",
    }
    assert ledger["run"] == 'python3 -m scripts.ci_plan ledger --base "$BASE_SHA"'
    assert contracts["permissions"] == {"contents": "read", "actions": "read"}


def test_fast_backend_reads_the_record_without_hand_listing_test_files():
    from scripts import ci_fast_tests

    source = Path(ci_fast_tests.__file__).read_text()
    assert '"fast-class.json"' in source
    assert "FastClass.read(data)" in source
    file_literals = [
        node.value for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and node.value.endswith(".py")
    ]
    assert not file_literals, file_literals


def test_checks_downloads_attempt_reports_for_the_default_dispatch():
    jobs = _workflow_jobs()
    checks = jobs["checks"]
    assert checks["permissions"] == {"contents": "read", "actions": "read"}
    assert checks["timeout-minutes"] == "${{ github.event_name == 'workflow_dispatch' && 8 || 4 }}"
    download, verify = checks["steps"][-2:]
    assert " ".join(download["if"].split()) == (
        "${{ !cancelled() && github.event_name == 'workflow_dispatch' }}"
    )
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {"pattern": "backend-acceptance-*", "path": "backend-reports"}
    assert verify["run"] == "python3 -m scripts.ci_plan verify automatic"
    for job, name in (
        ("ory", "backend-acceptance"),
        ("ory-journey", "backend-acceptance-ory-journey"),
    ):
        artifact = next(
            step for step in jobs[job]["steps"]
            if step.get("with", {}).get("name", "").startswith("backend-acceptance")
        )
        assert artifact["with"]["name"] == name + "-${{ github.run_attempt }}"
    reports = jobs["ory"]["outputs"]
    assert reports["acceptance_attempt"] == "${{ steps.backend.outputs.attempt }}"


def test_complete_workflow_triggers_permissions_and_bound():
    root = Path(__file__).resolve().parents[2] / ".github/workflows"
    workflow = yaml.safe_load((root / "complete.yml").read_text())
    automatic = yaml.safe_load((root / "ci.yml").read_text())
    assert workflow["name"] == "Complete"
    assert workflow[True] == {
        "push": {"branches": ["master"]},
        "schedule": [{"cron": "0 20 * * *"}],
        "workflow_dispatch": None,
    }
    assert workflow["concurrency"]["group"].startswith("complete-")
    assert automatic["concurrency"]["group"].startswith("ci-")
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    expected = {
        job: {"contents": "read", "actions": "read"}
        for job in ("complete-plan", "complete-record", "complete-verdict")
    } | {"classify": {"contents": "read", "actions": "write"}}
    assert {job: settings["permissions"] for job, settings in jobs.items()
            if "permissions" in settings} == expected
    assert jobs["complete-plan"]["needs"] == "classify"
    assert jobs["complete-shard"]["needs"] == "complete-plan"
    assert jobs["complete-record"]["needs"] == "complete-shard"
    upload = next(
        step["with"] for step in jobs["complete-record"]["steps"]
        if step.get("with", {}).get("path") == ".fixture-usage.json"
    )
    assert upload["name"] == "${{ steps.merge.outputs.fixtures }}"
    assert upload["include-hidden-files"] is True
    assert upload["if-no-files-found"] == "error"
    assert jobs["complete-record"]["timeout-minutes"] == 6
    verdict = jobs["complete-verdict"]
    assert verdict["if"] == "${{ always() }}"
    # Beside the record: the run, whose end a release waits for, is red when either is.
    assert set(verdict["needs"]) == {"classify", "complete-plan", "complete-shard"}
    assert not any("complete-record" in str(step) for step in verdict["steps"])
    assert verdict["steps"][-2]["run"] == "python3 -m scripts.ci_plan verify complete"
    noise_upload = verdict["steps"][-1]
    assert noise_upload["uses"].startswith("actions/upload-artifact@")
    assert noise_upload["if"] == "${{ !cancelled() && hashFiles('backend-noise.json') != '' }}"
    assert noise_upload["continue-on-error"] is True
    assert noise_upload["with"] == {
        "name": "backend-noise-${{ github.run_attempt }}",
        "path": "backend-noise.json",
        "retention-days": 30,
        "if-no-files-found": "error",
    }
    assert verdict["timeout-minutes"] == 10
    assert jobs["complete-shard"]["strategy"]["fail-fast"] is False


@pytest.mark.parametrize(("name", "when"), [
    ("complete-record", ""),
    ("complete-verdict", "needs.complete-shard.result == 'success'"),
])
def test_a_failed_download_of_the_shard_reports_is_tried_once_more(name, when):
    steps = _workflow_jobs("complete.yml")[name]["steps"]
    first, second = (step for step in steps
                     if step.get("uses", "").startswith("actions/download-artifact@"))
    assert steps.index(second) == steps.index(first) + 1
    assert (first["id"], first["continue-on-error"]) == ("download", True)
    assert first.get("if", "") == when
    failed = "steps.download.outcome != 'success'"
    assert second["if"] == " && ".join(filter(None, (when, failed)))
    assert (first["uses"], first["with"]) == (second["uses"], second["with"])
    assert "continue-on-error" not in second, "without every report nothing may pass"


@pytest.mark.parametrize(("name", "whole"), [
    ("classify", True), ("complete-plan", False), ("complete-shard", True),
    ("complete-record", False), ("complete-verdict", True),
])
def test_the_complete_jobs_that_take_the_whole_history_leave_old_file_texts_out(name, whole):
    checkout = next(step for step in _workflow_jobs("complete.yml")[name]["steps"]
                    if step.get("uses", "").startswith("actions/checkout@"))
    history = {"fetch-depth": 0, "filter": "blob:none"} if whole else {}
    assert checkout["with"] == history | {"persist-credentials": False}


def test_no_job_of_the_checks_takes_the_whole_history_with_every_old_text():
    whole = {name: step["with"].get("filter") for name, job in _workflow_jobs("ci.yml").items()
             for step in job.get("steps", [])
             if step.get("uses", "").startswith("actions/checkout@")
             and step["with"].get("fetch-depth") == 0}
    assert {"classify", "contracts", "graph-reader-pins", "codeql-python"} <= set(whole)
    assert set(whole.values()) == {"blob:none"}


def test_portal_static_retries_once_and_night_keeps_zero_retries():
    portal_steps = _workflow_jobs("ci.yml")["portal-static"]["steps"]
    portal_runs = [step.get("run", "") for step in portal_steps]
    assert "npm run check --prefix portal -- --retry 1" in portal_runs
    night_runs = [step.get("run", "") for step in _workflow_jobs("night.yml")["web"]["steps"]]
    assert any("npm run check --prefix portal" in run for run in night_runs)
    assert not any("--retry" in run for run in night_runs)


def test_complete_durations_are_kept_and_reported_by_the_record():
    jobs = _workflow_jobs("complete.yml")
    upload = next(
        step["with"] for step in jobs["complete-record"]["steps"]
        if step.get("with", {}).get("name") == "complete-durations"
    )
    assert upload["path"].splitlines() == ["test-durations.json", "fast-class.json"]
    assert upload["if-no-files-found"] == "error"
    last = jobs["complete-record"]["steps"][-1]
    assert 'python3 -m scripts.ci_plan complete summary "$started"' in last["run"]


@pytest.mark.parametrize(("ref", "admitted"), [
    ("refs/heads/master", True),
    ("refs/heads/Master", False),
    ("refs/heads/feature", False),
    ("refs/tags/master", False),
])
def test_complete_admits_only_the_exact_branch_before_checkout(monkeypatch, ref, admitted):
    classify = _workflow_jobs("complete.yml")["classify"]
    admission, checkout, _stopped, again, plan = classify["steps"]
    assert admission["shell"] == "bash" and "if" not in admission
    assert checkout["with"]["persist-credentials"] is False and "if" not in checkout
    assert again["with"] == checkout["with"]
    assert "if" not in plan
    monkeypatch.setenv("GITHUB_REF", ref)
    result = subprocess.run(  # noqa: S603 - trusted repo workflow
        ["bash", "-eo", "pipefail", "-c", admission["run"]], check=False,
    )
    assert result.returncode == (0 if admitted else 1)


def test_ci_keeps_manual_dispatch_and_owns_no_complete_jobs():
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    assert set(workflow[True]) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert set(workflow[True]["workflow_dispatch"]["inputs"]) == {
        "level", "tests", "repeat", "context", "stress",
    }
    assert all(not job.startswith("complete-") for job in workflow["jobs"])
    assert "codeql-python" in workflow["jobs"]
    assert workflow["jobs"]["codeql-python"]["timeout-minutes"] == (
        "${{ (github.event_name == 'workflow_dispatch' || github.event_name == 'schedule')"
        " && 30 || 10 }}"
    )


def test_named_dispatch_is_a_single_ten_minute_job():
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert "named" in inputs["level"]["options"]
    assert inputs["tests"]["type"] == inputs["repeat"]["type"] == "string"
    assert inputs["context"]["options"] == ["node", "file", "worker"]
    jobs = workflow["jobs"]
    named = jobs["named"]
    assert named["if"] == "github.event_name == 'workflow_dispatch' && inputs.level == 'named'"
    assert named["runs-on"] == "ubuntu-latest" and named["timeout-minutes"] == 10
    assert "strategy" not in named and "needs" not in named
    assert named["permissions"] == {"contents": "read", "actions": "read"}
    for name, job in jobs.items():
        if name != "named":
            assert "inputs.level != 'named'" in job["if"], name
    checkout, baseline, validate = named["steps"][:3]
    assert checkout["with"]["persist-credentials"] is False
    assert baseline["run"].strip() == "bash scripts/ci-apt-baseline.sh"
    assert validate["run"] == "python3 -m scripts.ci_plan named plan named-plan.json named-results"


@pytest.mark.parametrize("stress", ["off", "on"])
def test_named_workflow_passes_both_stress_modes_to_validation(stress):
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert stress in inputs["stress"]["options"]
    assert inputs["stress"]["default"] == "off"
    steps = workflow["jobs"]["named"]["steps"]
    validate = steps[2]
    assert validate["env"]["NAMED_STRESS"] == "${{ inputs.stress }}"
    run = next(step for step in steps if step.get("name") == "Run named tests")
    assert run["run"].endswith(
        "uv run python -m scripts.ci_plan named run named-plan.json named-results\n"
    )


def stage_complete_run(tmp_path, monkeypatch, report):
    """Stage a successful complete master run with local shard reports."""
    from scripts import ci_ledger, testmon_record
    from scripts.ci_shards import SHARDS

    for index in range(SHARDS):
        shard = tmp_path / "backend-reports" / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        (shard / "phase-0.xml").write_bytes(report(index))
        (shard / "pytest-exit").write_text("0")
    ledger = tmp_path / ci_ledger.LEDGER
    ledger.parent.mkdir()
    ledger.write_text("")

    def unavailable(*args, **kwargs):
        raise RuntimeError("GitHub history unavailable")

    monkeypatch.setattr(testmon_record, "_gh", unavailable)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/master")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/nora")
    monkeypatch.setenv("GITHUB_RUN_ID", "60")
    monkeypatch.setenv("COMPLETE_PUSH", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "complete"])
    needs = {job: {"result": "success"}
             for job in ("classify", "complete-plan", "complete-shard")}
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("NEEDS", json.dumps(needs))
