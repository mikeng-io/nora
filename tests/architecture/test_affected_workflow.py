"""The affected level's workflow: when it runs, what it may read, and what it uploads."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_shards

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
SOURCE = (WORKFLOWS / "affected.yml").read_text()
WORKFLOW = yaml.safe_load(SOURCE)
JOBS = WORKFLOW["jobs"]
SERVICE_STEPS = (
    "actions/setup-node@",
    "Install backend test dependencies and start Ory",
)


def _service_steps(job: dict) -> list[dict]:
    return [step for step in job["steps"]
            if step.get("uses", "").startswith(SERVICE_STEPS) or step.get("name") in SERVICE_STEPS]


def test_it_runs_on_pull_request_events_only():
    assert WORKFLOW[True] == {"pull_request": {
        "types": ["opened", "synchronize", "reopened", "ready_for_review"],
    }}
    assert "pull_request_target" not in SOURCE and "workflow_dispatch" not in SOURCE


def test_a_draft_event_skips_every_job_and_a_ready_one_concludes_acceptance():
    plan, shard, acceptance = JOBS["affected-plan"], JOBS["affected-shard"], JOBS["acceptance"]
    assert set(JOBS) == {"affected-plan", "affected-shard", "acceptance"}
    assert plan["if"] == "github.event.pull_request.draft == false"
    assert shard["needs"] == "affected-plan"
    assert acceptance["needs"] == ["affected-plan", "affected-shard"]
    assert acceptance["if"] == "${{ !cancelled() && github.event.pull_request.draft == false }}"


def test_a_drafts_skipped_verdict_never_carries_the_required_check_name():
    assert JOBS["acceptance"]["name"] == (
        "${{ github.event.pull_request.draft && 'acceptance skipped on a draft' || 'acceptance' }}"
    )


def test_zero_shards_skip_the_shard_job_by_its_own_condition():
    shard = JOBS["affected-shard"]
    assert shard["if"] == "needs.affected-plan.outputs.count != '0'"
    matrix = "${{ fromJSON(needs.affected-plan.outputs.matrix) }}"
    assert shard["strategy"]["matrix"]["shard"] == matrix
    assert "always()" not in shard["if"] and "cancelled()" not in shard["if"]


def test_permissions_are_read_only_and_no_secret_is_read():
    assert WORKFLOW["permissions"] == {"contents": "read"}
    for name, job in JOBS.items():
        granted = job.get("permissions", {})
        assert set(granted.items()) <= {("contents", "read"), ("actions", "read")}, name
    assert "secrets." not in SOURCE
    assert all(step.get("with", {}).get("persist-credentials") is False
               for job in JOBS.values() for step in job["steps"]
               if step.get("uses", "").startswith("actions/checkout@"))


def test_a_newer_run_for_the_same_pull_request_cancels_the_older():
    assert WORKFLOW["concurrency"] == {
        # A draft's event runs nothing, so it is in a group of its own and cancels no run.
        "group": "affected-${{ github.event.pull_request.number }}"
                 "-${{ github.event.pull_request.draft }}",
        "cancel-in-progress": True,
    }


def test_jobs_check_out_full_history_and_keep_bounded_timeouts():
    for name, minutes in (("affected-plan", 5), ("acceptance", 4)):
        assert JOBS[name]["timeout-minutes"] == minutes, name
    assert JOBS["affected-plan"]["outputs"]["full"] == "${{ steps.plan.outputs.full }}"
    assert JOBS["affected-shard"]["timeout-minutes"] == (
        "${{ needs.affected-plan.outputs.full == 'true' && 20 || 14 }}"
    )
    complete = yaml.safe_load((WORKFLOWS / "complete.yml").read_text())["jobs"]
    for name, job in (
        ("affected-plan", JOBS["affected-plan"]),
        ("affected-shard", JOBS["affected-shard"]),
        ("complete-shard", complete["complete-shard"]),
    ):
        checkout = job["steps"][0]
        assert checkout["uses"].startswith("actions/checkout@")
        assert checkout["with"].get("fetch-depth") == 0, name


def test_python_jobs_set_up_through_the_shared_action():
    for name in ("affected-plan", "affected-shard"):
        steps = JOBS[name]["steps"]
        assert {"uses": "./.github/actions/setup-python-env"} in steps, name
    judge = JOBS["acceptance"]["steps"]
    setup = {"uses": "./.github/actions/setup-python-env", "with": {"venv-on-path": "true"}}
    runs = [step for step in judge if step.get("run") not in (None, "pkill -9 '^git' || true")]
    assert [step["run"] for step in runs] == ["python3 -m scripts.ci_plan verify affected"]
    assert judge.index(setup) < judge.index(runs[0]), "the verdict runs in the pinned environment"
    assert "astral-sh/setup-uv" not in SOURCE and "uv sync" not in SOURCE


def test_shards_never_fail_fast_and_run_with_the_complete_shards_services():
    shard = JOBS["affected-shard"]
    assert shard["strategy"]["fail-fast"] is False
    complete = yaml.safe_load((WORKFLOWS / "complete.yml").read_text())["jobs"]["complete-shard"]
    assert json.dumps(_service_steps(shard)).replace("affected-plan", "complete-plan") == (
        json.dumps(_service_steps(complete)))
    assert len(_service_steps(shard)) == len(SERVICE_STEPS)
    assert shard["steps"][0] == complete["steps"][0], "both check out the same history"
    assert shard["env"] == complete["env"]
    run = next(step for step in shard["steps"] if step.get("name") == "Run planned test files")
    assert run["env"]["NORA_TEST_CHROME_REQUIRED"] == "1"
    assert run["run"].rstrip().endswith('uv run python -m scripts.ci_plan affected shard "$SHARD"')


def _services(
    tmp_path: Path, broken: str | None, tools: dict[str, str] | None = None, **env: str,
) -> subprocess.CompletedProcess[str]:
    """Run the script with a stand-in for each of its tools, of which `broken` fails."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "bin").mkdir()
    for name, path in (("apt", "scripts/ci-apt-baseline.sh"),
                       ("chromium", "scripts/ci-chromium.sh"), ("ory", "bin/docker"),
                       ("python", "bin/python3"), ("sudo", "bin/sudo"), ("ffmpeg", "bin/ffmpeg"),
                       ("ffprobe", "bin/ffprobe")):
        (tmp_path / path).write_text(
            f"#!/bin/sh\necho {name} spoke\nexit {int(name == broken)}\n")
        if name == broken == "ory":  # Compose fails, and the pull of the media tools does not.
            (tmp_path / path).write_text(
                '#!/bin/sh\necho ory spoke\n[ "$1" != compose ]\n')
        (tmp_path / path).chmod(0o755)
    for name, text in {"sleep": "", **(tools or {})}.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{text}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    # The machine that runs this test has a plan of its own.
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("SHARD")}
    return subprocess.run(  # noqa: S603 - this checkout's own script
        ["bash", ROOT / "scripts/ci-backend-services.sh"],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
        env={**inherited, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", **env},
    )


@pytest.mark.parametrize("broken", [None, "apt", "chromium", "ory", "ffprobe"])
def test_a_shard_starts_no_tests_when_a_service_is_missing(tmp_path, broken):
    """The parts run side by side, and one that fails still fails the step, with its output."""
    run = _services(tmp_path, broken)
    assert run.returncode == (1 if broken else 0)
    assert run.stdout.count("FAILED") == (1 if broken else 0)
    assert f"{broken or 'ory'} spoke" in run.stdout


@pytest.mark.parametrize("lost", [1, 2])
@pytest.mark.parametrize("image", ["ffmpeg", "pgvector", "rustfs", "compose"])
def test_one_lost_download_starts_the_tests_all_the_same_and_two_do_not(tmp_path, image, lost):
    (tmp_path / ".github").mkdir()
    shutil.copy(ROOT / ".github/ci-images.txt", tmp_path / ".github")
    tries = tmp_path / "tries"
    run = _services(tmp_path, None, {
        "python3": 'echo "$4"',
        "docker": f"""case "$*" in
          *{image}*pull*|*pull*{image}*)
            echo "$*" >> {tries}; [ "$(wc -l < {tries})" -gt {lost} ] ;;
        esac""",
    })
    assert run.returncode == lost - 1, run.stdout + run.stderr
    asked = tries.read_text().splitlines()
    assert len(asked) == 2 and len(set(asked)) == 1


@pytest.mark.parametrize(("shard", "asked"), [
    ("0", False), ("1", True), ("no number", True)])
def test_only_the_machine_whose_tests_draw_a_chart_asks_the_package_server(tmp_path, shard, asked):
    plan = json.dumps([[KEPT], [KEPT, "tests/unit/test_nora_render.py"]])
    assert (ROOT / "tests/unit/test_nora_render.py").is_file()
    run = _services(tmp_path, None, SHARDS=plan, SHARD=shard)
    assert run.returncode == 0, run.stdout
    assert ("apt spoke" in run.stdout) is asked


def test_every_machine_of_tests_tells_the_services_which_files_it_has():
    for name, job in (("affected", "affected-shard"), ("complete", "complete-shard"),
                      ("night", "backend")):
        steps = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())["jobs"][job]["steps"]
        services, tests = (step for step in steps if "SHARDS" in step.get("env", {}))
        assert services["run"] == "bash scripts/ci-backend-services.sh"
        assert services["env"].items() <= tests["env"].items(), name


@pytest.mark.parametrize(("exit_code", "fails"), [("0", False), ("1", True)])
def test_a_shard_uploads_its_report_and_then_fails_on_failed_tests(tmp_path, exit_code, fails):
    steps = JOBS["affected-shard"]["steps"]
    run = next(i for i, step in enumerate(steps) if step.get("name") == "Run planned test files")
    upload, verdict = steps[run + 1:]
    assert upload["uses"].startswith("actions/upload-artifact@") and "if" not in upload
    assert upload["with"]["path"] == "affected-result/"
    assert upload["with"]["if-no-files-found"] == "error"
    assert "if" not in verdict
    (tmp_path / "affected-result").mkdir()
    (tmp_path / "affected-result/pytest-exit").write_text(exit_code)
    result = subprocess.run(  # noqa: S603 - trusted repo workflow
        ["bash", "-eo", "pipefail", "-c", verdict["run"]], cwd=tmp_path, check=False,
    )
    assert (result.returncode != 0) is fails


def test_it_writes_no_record_and_uploads_only_reports_and_the_plan():
    assert "--testmon" not in SOURCE
    uploads = [step for job in JOBS.values() for step in job["steps"]
               if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert [step["with"]["name"] for step in uploads] == [
        "affected-selection",
        "backend-acceptance-shard-${{ matrix.shard }}-${{ github.run_attempt }}",
    ]
    assert JOBS["affected-plan"]["steps"][-1]["if"] == "steps.plan.outputs.reused == 'false'"
    names = re.findall(r"name: (\S+)", SOURCE)
    assert not [name for name in names
                if name.startswith(("testmon-data", "fixture-usage", "complete-durations"))]


def test_the_automatic_level_takes_its_guards_from_the_plumbing_inventory():
    from scripts import ci_fast_tests

    source = Path(ci_fast_tests.__file__).read_text()
    assert "*_TEST_LEVELS, *PLUMBING_GUARDS" in source
    assert ci_fast_tests._TEST_LEVELS == ("tests/unit", "tests/domain")


def test_the_inventory_comes_from_pytests_own_deselection_in_that_run(tmp_path):
    """Workers record their own deselection; a pytest a test starts inherits none of it."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_kept.py").write_text(
        "import os\n\ndef test_kept():\n"
        "    assert 'NORA_SHARD_INVENTORY' not in os.environ\n"
        "    assert 'PYTEST_PLUGINS' not in os.environ\n",
    )
    (project / "test_marked.py").write_text(
        "import pytest\n\npytestmark = pytest.mark.network\n\ndef test_marked():\n    pass\n",
    )
    seen = tmp_path / "seen"
    seen.mkdir()
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_PLUGINS": "scripts.ci_shards",
           ci_shards.INVENTORY_ENV: str(seen)}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider",
         "-m", "not network", "test_kept.py", "test_marked.py"],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    records = [json.loads(path.read_text()) for path in seen.glob("*.json")]
    assert len(records) == 2
    assert all(record == {"selected": ["test_kept.py"], "deselected": ["test_marked.py"]}
               for record in records)


def _fake_gate(monkeypatch, code, outcomes, *, deselected=(), selected=()):
    """Stand in for the pytest_gate process: its JUnit report and its processes' inventory."""
    from tests.architecture.test_ci_plan_ledger import _xml

    calls = []

    def run(command, *, check, env):
        calls.append(command)
        junit = Path(command[command.index("--junit-dir") + 1])
        for file, cases in outcomes.items():
            (junit / f"phase-{len(list(junit.iterdir()))}.xml").write_bytes(_xml(cases, file))
        if not outcomes:
            (junit / "phase-0.xml").write_bytes(_xml({}))
        record = {"selected": sorted({*outcomes, *selected}), "deselected": sorted(deselected)}
        (Path(env[ci_shards.INVENTORY_ENV]) / "worker.json").write_text(json.dumps(record))
        assert "scripts.ci_shards" in env["PYTEST_PLUGINS"].split(",")
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


KEPT, SMOKE = "tests/unit/test_kept.py", "tests/test_smoke_example.py"
PLANNED = sorted([KEPT, SMOKE])


@pytest.mark.parametrize(("code", "exit_file"), [(0, "0"), (1, "1")])
def test_a_shard_records_its_inventory_and_pytests_exit(tmp_path, monkeypatch, code, exit_file):
    monkeypatch.chdir(tmp_path)
    outcome = "failure" if code else "passed"
    calls = _fake_gate(monkeypatch, code, {KEPT: {"test_kept": outcome}}, deselected=[SMOKE])
    assert ci_shards.run_affected_shard(0, [SMOKE, KEPT]) == 0
    assert calls == [[sys.executable, "-m", "scripts.pytest_gate", "--listed-skips", "--junit-dir",
                      ci_shards.AFFECTED_RESULT, *PLANNED]]
    bundle = tmp_path / ci_shards.AFFECTED_RESULT
    assert json.loads((bundle / "inventory.json").read_text()) == {
        "planned": PLANNED, "deselected": [SMOKE],
    }
    assert (bundle / "pytest-exit").read_text() == exit_file


def test_a_planned_file_with_neither_a_case_nor_a_deselection_fails_the_shard(
    tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    _fake_gate(monkeypatch, 0, {KEPT: {"test_kept": "passed"}}, selected=[SMOKE])
    with pytest.raises(ValueError, match=f"omits planned files: {SMOKE}"):
        ci_shards.run_affected_shard(0, [KEPT, SMOKE])


@pytest.mark.parametrize(("deselected", "succeeds"), [([SMOKE, KEPT], True), ([SMOKE], False)])
def test_pytest_collecting_nothing_passes_only_when_every_file_is_deselected(
    tmp_path, monkeypatch, deselected, succeeds,
):
    monkeypatch.chdir(tmp_path)
    _fake_gate(monkeypatch, 5, {}, deselected=deselected)
    if succeeds:
        assert ci_shards.run_affected_shard(0, [KEPT, SMOKE]) == 0
        bundle = tmp_path / ci_shards.AFFECTED_RESULT
        assert json.loads((bundle / "inventory.json").read_text())["deselected"] == PLANNED
        assert (bundle / "pytest-exit").read_text() == "0"
    else:
        with pytest.raises(ValueError, match="omits planned files"):
            ci_shards.run_affected_shard(0, [KEPT, SMOKE])


def test_a_shard_stops_on_a_pytest_error_without_a_report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _fake_gate(monkeypatch, 2, {KEPT: {"test_kept": "passed"}})
    assert ci_shards.run_affected_shard(0, [KEPT]) == 2
    assert not (tmp_path / ci_shards.AFFECTED_RESULT / "pytest-exit").exists()
