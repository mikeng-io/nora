"""Real process admission and the canonical pytest phase/failure boundary; no Docker."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import textwrap
from contextlib import suppress
from pathlib import Path

import pytest

from scripts import pytest_gate as gate

ROOT = Path(__file__).resolve().parents[2]


def test_admission_covers_a_non_atomic_lock_downgrade(tmp_path, monkeypatch):
    lock = tmp_path / "host.lock"
    real = fcntl.flock
    interleaved = []

    def flock(fd, operation):
        if operation == fcntl.LOCK_SH and not interleaved:
            interleaved.append(True)
            real(fd, fcntl.LOCK_UN)
            with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(lock):
                pytest.fail("a second controller entered during conversion")
        real(fd, operation)

    monkeypatch.setattr(fcntl, "flock", flock)
    with gate.host_lease(lock):
        assert interleaved == [True]


def _holder(path: Path, generation: str) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 — this interpreter, generated lock-holder script
        [sys.executable, "-c", textwrap.dedent("""
            import sys
            from pathlib import Path
            from scripts.pytest_gate import host_lease
            with host_lease(Path(sys.argv[1]), sys.argv[2]):
                print('held', flush=True)
                sys.stdin.read()
        """), str(path), generation],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )


def test_workers_retain_admission_after_controller_exit_and_reject_stale_generation(tmp_path):
    lock = tmp_path / "host.lock"
    worker = None
    try:
        with gate.host_lease(lock) as generation:
            worker = _holder(lock, generation)
            assert worker.stdout is not None
            assert worker.stdout.readline().strip() == "held"
            with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(lock):
                pytest.fail("second controller entered")
        # The controller is gone; the independently held worker lease still blocks a new job.
        with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(lock):
            pytest.fail("worker's live lease was lost")
    finally:
        if worker is not None:
            worker.kill()
            worker.communicate(timeout=5)
    with gate.host_lease(lock) as replacement:
        assert replacement != generation
        with pytest.raises(RuntimeError, match="lease changed"), gate.host_lease(lock, generation):
            pytest.fail("late worker joined a different job")


def _project(tmp_path: Path) -> tuple[Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    lock = tmp_path / "shared-host.lock"
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\nfrom scripts import pytest_gate\n"
        f"pytest_gate.LOCK_PATH = Path({str(lock)!r})\n"
        f"pytest_gate.PROJECT_ROOT = Path({str(tmp_path)!r})\n"
        "pytest_plugins = ['scripts.pytest_gate']\n"
    )
    (tmp_path / "test_generated.py").write_text(
        "from pathlib import Path\nimport os, pytest\n"
        "@pytest.mark.parametrize('attempt', [0, 1])\n"
        "def test_it(attempt):\n"
        "    assert '_NORA_PYTEST_GENERATION' not in os.environ\n"
        "    Path(f'ran-{attempt}').write_text('ran')\n"
    )
    return tmp_path, lock


def _pytest(
    root: Path, *args: str, generation: str | None = None, cwd: Path | None = None,
    max_workers: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""}
    # The default cap is the subject unless a case sets the CI runner's override.
    env.pop("NORA_TEST_MAX_WORKERS", None)
    if max_workers is not None:
        env["NORA_TEST_MAX_WORKERS"] = max_workers
    if generation is not None:
        env["_NORA_PYTEST_GENERATION"] = generation
    return subprocess.run(  # noqa: S603 — this interpreter, generated pytest project
        [sys.executable, "-m", "pytest", "-q", *args], cwd=cwd or root,
        env=env, start_new_session=True,  # a shared session with the CI job can hang its exit
        capture_output=True, text=True, timeout=120,
    )


def test_raw_pytest_refuses_second_job_before_starting_workers_then_runs_normally(tmp_path):
    root, lock = _project(tmp_path)
    with gate.host_lease(lock) as generation:
        refused = _pytest(root, "-n", "2")
        assert refused.returncode == 4, refused.stdout + refused.stderr
        assert "host busy" in refused.stderr
        assert "bringing up nodes" not in refused.stdout
        assert not list(root.glob("ran-*"))
        delegated = _pytest(root, "-n", "2", generation=generation)
        assert delegated.returncode == 0, delegated.stdout + delegated.stderr
        assert "2 passed" in delegated.stdout
    allowed = _pytest(root, "-n", "2")
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr
    assert "2 passed" in allowed.stdout
    assert len(list(root.glob("ran-*"))) == 2
    with gate.host_lease(lock):
        pass  # actual worker/controller shutdown released every share


@pytest.mark.parametrize("workers", [None, "2", "3"])
def test_collection_can_read_the_catalogue_during_a_job_without_running_tests(tmp_path, workers):
    root, lock = _project(tmp_path)
    args = [] if workers is None else ["-n", workers]
    with gate.host_lease(lock):
        collected = _pytest(root, *args, "--collect-only")
        assert collected.returncode == 0, collected.stdout + collected.stderr
        assert "2 tests collected" in collected.stdout
        assert "bringing up nodes" not in collected.stdout
        assert not list(root.glob("ran-*"))
        refused = _pytest(root)
        assert refused.returncode == 4 and "host busy" in refused.stderr
        assert not list(root.glob("ran-*"))


def test_cutover_budget_collects_only_with_an_explicit_selector():
    path = "tests/infra/test_graph_query_cutover.py"
    selector = f"{path}::test_graph_query_cutover_budget"
    _, serial = gate.partition((str(ROOT / "tests"),))
    assert str(ROOT / path) not in serial
    default = _pytest(ROOT, "--collect-only", "tests/infra")
    assert default.returncode == 0, default.stderr
    assert selector not in default.stdout
    explicit = _pytest(ROOT, "--collect-only", selector)
    assert explicit.returncode == 0, explicit.stderr
    assert selector in explicit.stdout


def test_graph_query_wall_time_collects_only_with_an_explicit_selector():
    selectors = {
        "tests/infra/test_graph_query_wall_time.py": (
            "test_common_term_search_p95",
            "test_called_reply_route_cache_collection_diagnostic",
            "test_vector_seed_growth_on_independent_indexes[small]",
            "test_distinguishable_dense_recall_at_retrieval_budget",
        ),
        "tests/infra/test_graph_query_acceptance.py": (
            "test_graph_current_request_path_p95[small-ordinary]",
            "test_graph_seed_window_request_rows[small-above_budget]",
            "test_graph_in_window_real_shape_ceilings[7655]",
            "test_graph_real_lexical_scope_budget_p95[13000]",
            "test_graph_legacy_request_p95[small-10]",
            "test_graph_legacy_vector_p95[small-10]",
        ),
    }
    _, serial = gate.partition((str(ROOT / "tests"),))
    assert not set(serial).intersection(str(ROOT / path) for path in selectors)
    default = _pytest(ROOT, "--collect-only", "tests/infra")
    assert default.returncode == 0, default.stderr
    assert all(f"{path}::" not in default.stdout for path in selectors)
    explicit = [f"{path}::{name}" for path, names in selectors.items() for name in names]
    picked = _pytest(ROOT, "--collect-only", *explicit)
    assert picked.returncode == 0, picked.stderr
    assert all(selector in picked.stdout for selector in explicit)


def test_interrupt_stops_the_actual_child_and_releases_admission(tmp_path):
    lock = tmp_path / "host.lock"
    child = "import os, signal; print(os.getpid(), flush=True); signal.pause()"
    wrapper = subprocess.Popen(  # noqa: S603 — this interpreter, generated interrupt probe
        [sys.executable, "-c", textwrap.dedent("""
            import os, sys
            from pathlib import Path
            from scripts.pytest_gate import host_lease, _run
            with host_lease(Path(sys.argv[1])):
                rc = _run([sys.executable, '-c', sys.argv[2]], dict(os.environ))
            sys.exit(rc)
        """), str(lock), child],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    child_pid = None
    try:
        assert wrapper.stdout is not None
        child_pid = int(wrapper.stdout.readline())
        os.kill(child_pid, 0)  # positive control: the child really ran
        wrapper.send_signal(signal.SIGINT)
        wrapper.communicate(timeout=5)
        assert wrapper.returncode == 130
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
        child_pid = None
        with gate.host_lease(lock):
            pass
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.communicate(timeout=5)
        if child_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


def test_raw_pytest_cannot_bypass_worker_cap_or_parallelize_timing_contracts(tmp_path):
    root, _ = _project(tmp_path)
    capped = _pytest(root, "-n", "3")
    assert capped.returncode == 4 and "at most 2" in capped.stderr
    assert not list(root.glob("ran-*"))
    raised = _pytest(root, "-n", "3", max_workers="4")
    assert raised.returncode == 0, raised.stderr
    timing = root / gate.TIMING_TESTS[0]
    timing.parent.mkdir(parents=True)
    timing.write_text("def test_timing():\n    assert True\n")
    refused = _pytest(root, "-n", "2", str(timing))
    assert refused.returncode == 4 and "serial phase" in refused.stderr
    allowed = _pytest(root, str(timing))
    assert allowed.returncode == 0 and "1 passed" in allowed.stdout


def test_timing_admission_and_default_targets_are_independent_of_caller_cwd(tmp_path, monkeypatch):
    root, _ = _project(tmp_path / "checkout")
    outside = tmp_path / "caller"
    outside.mkdir()
    timing = root / gate.TIMING_TESTS[0]
    timing.parent.mkdir(parents=True)
    timing.write_text("def test_timing():\n    assert True\n")
    refused = _pytest(root, "-n", "2", str(timing), cwd=outside)
    assert refused.returncode == 4 and "serial phase" in refused.stderr
    assert "bringing up nodes" not in refused.stdout
    allowed = _pytest(root, str(timing), cwd=outside)
    assert allowed.returncode == 0 and "1 passed" in allowed.stdout
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.chdir(outside)
    commands = gate.phases([], 2)
    assert str(root / "tests") in commands[0]
    assert str(timing) in commands[1]


@pytest.mark.parametrize("targets", [
    [], ["tests"], ["tests/integration"],
    ["tests/integration/test_latency.py::test_specific"],
    ["tests/integration/subject/test_autonomous_journey_sdk.py",
     "tests/integration/test_managed_circle_cost.py"],
    ["tests/unit/test_engagement_pipeline.py", "tests/test_plain.py"],
    ["tests/test_plain.py"],
])
def test_phases_preserve_selected_targets_and_keep_timing_out_of_parallel(
    tmp_path, monkeypatch, targets,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gate, "PROJECT_ROOT", tmp_path)
    for name in (*gate.TIMING_TESTS, "tests/test_plain.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    commands = gate.phases(targets, 2)
    parallel = [c for c in commands if "-n" in c]
    serial = [c for c in commands if "-n" not in c]
    for command in parallel:
        assert all(f"--ignore={tmp_path / name}" in command for name in gate.TIMING_TESTS)
        assert command[command.index("-n") + 1] == "2"
    expected_serial = {
        (): [str(tmp_path / name) for name in gate.TIMING_TESTS],
        ("tests",): [str(tmp_path / name) for name in gate.TIMING_TESTS],
        ("tests/integration",): [str(tmp_path / name) for name in gate.TIMING_TESTS
                                  if name.startswith("tests/integration/")],
        ("tests/integration/test_latency.py::test_specific",): [
            "tests/integration/test_latency.py::test_specific"],
        ("tests/integration/subject/test_autonomous_journey_sdk.py",
         "tests/integration/test_managed_circle_cost.py"): [
            "tests/integration/subject/test_autonomous_journey_sdk.py",
            "tests/integration/test_managed_circle_cost.py",
        ],
        ("tests/unit/test_engagement_pipeline.py", "tests/test_plain.py"): [
            gate.TIMING_TESTS[1]],
        ("tests/test_plain.py",): [],
    }[tuple(targets)]
    assert [target for command in serial for target in command[4:]] == expected_serial
    for target in targets:
        assert any(target in command for command in commands)


@pytest.mark.parametrize(("results", "expected", "calls"), [
    ([0, 0], 0, 2), ([1, 0], 1, 2), ([1, 1], 1, 2), ([0, 1], 1, 2), ([1, 2], 2, 2), ([1, 5], 1, 2),
    ([2], 2, 1), ([5, 0], 0, 2), ([0, 5], 5, 2), ([-9], 137, 1),
])
def test_phase_failures_propagate_and_the_lease_spans_both_phases(
    tmp_path, monkeypatch, results, expected, calls,
):
    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "host.lock")
    seen = []

    def run(command, env):
        seen.append(command)
        with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(gate.LOCK_PATH):
            pytest.fail("another gate entered between phases")
        with gate.host_lease(gate.LOCK_PATH, env["_NORA_PYTEST_GENERATION"]):
            pass  # delegated controller genuinely joins the same lease
        return results[len(seen) - 1]

    monkeypatch.setattr(gate, "_run", run)
    assert gate.main([]) == expected
    assert len(seen) == calls
    with gate.host_lease(gate.LOCK_PATH):
        pass


def test_helper_subprocesses_do_not_depend_on_caller_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    test_workers_retain_admission_after_controller_exit_and_reject_stale_generation(tmp_path)
    test_interrupt_stops_the_actual_child_and_releases_admission(tmp_path)


@pytest.mark.parametrize("workers", [0, 2])
def test_failed_run_keeps_a_cost_receipt_without_double_counting_workers(tmp_path, workers):
    root, _ = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    generated = root / "test_generated.py"
    generated.write_text(generated.read_text() + textwrap.dedent("""
            assert attempt == 0

        @pytest.mark.xfail(reason='generated expected failure')
        def test_xfail():
            assert False

        @pytest.mark.xfail(reason='generated unexpected pass')
        def test_xpass():
            assert True

        @pytest.mark.xfail(reason='generated strict unexpected pass', strict=True)
        def test_strict_xpass():
            assert True
    """))
    result = _pytest(root, "-n", str(workers))
    assert result.returncode == 1, result.stdout + result.stderr
    receipt, = (root / ".git").glob("nora-test-cost-*.json")
    phase, = json.loads(receipt.read_text())["phases"]
    assert phase["rc"] == 1
    assert phase["selected_count"] == 5
    assert len(phase["selected_sha256"]) == 64
    assert phase["outcome_counts"] == {"failed": 2, "passed": 1, "xfailed": 1, "xpassed": 1}
    assert phase["servers"] == []


@pytest.mark.parametrize("failure", [False, True])
def test_phase_reports_preserve_failures_and_do_not_overwrite_each_other(
    tmp_path, monkeypatch, failure,
):
    import xml.etree.ElementTree as ET

    root, lock = _project(tmp_path / "project")
    timing = root / gate.TIMING_TESTS[0]
    timing.parent.mkdir(parents=True)
    timing.write_text(f"def test_timing():\n    assert {not failure!r}\n")
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "LOCK_PATH", lock)
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    reports = tmp_path / "results"
    rc = gate.main(["--workers", "0", "--junit-dir", str(reports),
                    str(root / "test_generated.py"), str(timing)])
    assert rc == int(failure)
    reports = sorted(reports.glob("*.xml"))
    assert len(reports) == 2
    cases = [case for report in reports for case in ET.parse(report).iter("testcase")]  # noqa: S314 — generated local reports
    assert len(cases) == 3
    assert sum(case.find("failure") is not None for case in cases) == int(failure)
