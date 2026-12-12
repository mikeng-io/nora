"""Real process admission and the canonical pytest phase/failure boundary; no Docker."""

from __future__ import annotations

import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import textwrap
from contextlib import suppress
from pathlib import Path

import pytest

from scripts import ci_ledger, ci_shards, pytest_cost
from scripts import pytest_gate as gate

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def single_slot(monkeypatch):
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", "1")
    monkeypatch.setenv("NORA_TEST_WAIT_SECONDS", "0")


def test_admission_covers_a_non_atomic_lock_downgrade(tmp_path, monkeypatch, single_slot):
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


def _holder(path: Path, generation: str | None = None, *, wait: str = "0") -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 — this interpreter, generated lock-holder script
        [sys.executable, "-c", textwrap.dedent("""
            import sys
            from pathlib import Path
            from scripts.pytest_gate import host_lease
            with host_lease(Path(sys.argv[1]), sys.argv[2] or None) as token:
                print('held:' + token, flush=True)
                sys.stdin.read()
        """), str(path), generation or ""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT), "NORA_TEST_WAIT_SECONDS": wait},
    )


def _process_line(process: subprocess.Popen[str]) -> str:
    assert process.stdout is not None
    readable, _, _ = select.select([process.stdout], [], [], 5)
    assert readable, "the test process produced no admission event"
    return process.stdout.readline().strip()


def _held(process: subprocess.Popen[str]) -> str:
    line = _process_line(process)
    assert line.startswith("held:"), line
    return line.removeprefix("held:")


def test_workers_retain_admission_after_controller_exit_and_reject_stale_generation(
    tmp_path, single_slot,
):
    lock = tmp_path / "host.lock"
    worker = None
    try:
        with gate.host_lease(lock) as generation:
            worker = _holder(lock, generation)
            assert _held(worker) == generation
            with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(lock):
                pytest.fail("second controller entered")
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


def test_two_jobs_run_together_and_the_next_waits_until_a_slot_frees(tmp_path, monkeypatch):
    lock = tmp_path / "host.lock"
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", "2")
    monkeypatch.setenv("NORA_TEST_WAIT_SECONDS", "0")
    workers = []
    try:
        with gate.host_lease(lock) as first:
            second = _holder(lock)
            workers.append(second)
            assert _held(second) != first
            with pytest.raises(RuntimeError, match="Nora test host busy"), gate.host_lease(lock):
                pytest.fail("a third job entered a two-slot pool")
            expiring = _holder(lock, wait="0.05")
            workers.append(expiring)
            output, _ = expiring.communicate(timeout=5)
            assert expiring.returncode != 0
            assert "waiting for test slots" in output
            assert "Nora test host busy" in output
            waiting = _holder(lock, wait="10")
            workers.append(waiting)
            assert "waiting" in _process_line(waiting).lower()
            assert waiting.poll() is None
            second.communicate(timeout=5)
            assert second.returncode == 0
            assert _held(waiting) != first
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.communicate(timeout=5)


def test_killed_controller_leaves_its_slot_to_its_live_worker(tmp_path, monkeypatch):
    lock = tmp_path / "host.lock"
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", "2")
    monkeypatch.setenv("NORA_TEST_WAIT_SECONDS", "0")
    processes = []
    try:
        with gate.host_lease(lock):
            controller = _holder(lock)
            processes.append(controller)
            token = _held(controller)
            worker = _holder(lock, token)
            processes.append(worker)
            assert _held(worker) == token
            controller.kill()
            controller.communicate(timeout=5)
            assert controller.returncode == -signal.SIGKILL
            with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(lock):
                pytest.fail("the live worker lost its slot")
            worker.kill()
            worker.communicate(timeout=5)
            assert worker.returncode == -signal.SIGKILL
            with pytest.raises(RuntimeError, match="lease changed"), gate.host_lease(lock, token):
                pytest.fail("a generation without a live owner rejoined")
            with gate.host_lease(lock) as replacement:
                assert replacement != token
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)


def test_invalid_job_limit_refuses_with_a_configuration_error(tmp_path, monkeypatch):
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", "0")
    with pytest.raises(RuntimeError, match="NORA_TEST_HOST_JOBS"), gate.host_lease(
        tmp_path / "host.lock"
    ):
        pytest.fail("a job limit below one was admitted")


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


def test_raw_pytest_refuses_second_job_before_starting_workers_then_runs_normally(
    tmp_path, single_slot,
):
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
def test_collection_can_read_the_catalogue_during_a_job_without_running_tests(
    tmp_path, workers, single_slot,
):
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


@pytest.mark.parametrize("replay", [False, True])
def test_timing_phase_requires_all_slots_before_it_runs(tmp_path, monkeypatch, replay):
    root, lock = _project(tmp_path)
    timing = root / gate.TIMING_TESTS[0]
    timing.parent.mkdir(parents=True)
    timing.write_text(textwrap.dedent("""
        import pytest
        from scripts import pytest_gate as gate

        def test_timing():
            with pytest.raises(RuntimeError, match="host busy"), gate.host_lease(gate.LOCK_PATH):
                pytest.fail("a competing job entered during a timing test")
    """))
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", "2")
    monkeypatch.setenv("NORA_TEST_WAIT_SECONDS", "0")
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "LOCK_PATH", lock)
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    args = [str(timing)]
    if replay:
        manifest = root / "replay"
        manifest.write_text(timing.relative_to(root).as_posix() + "::test_timing\n")
        args = ["--replay", str(manifest)]
    with gate.host_lease(lock) as token:
        monkeypatch.setenv("_NORA_PYTEST_GENERATION", token)
        refused = gate.main(args)
        assert refused == 2
    assert gate.main(args) == 0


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
    ([0, 0], 0, 2), ([1, 0], 1, 2), ([1, 1], 1, 2),
    ([0, 1], 1, 2), ([1, 2], 2, 2), ([1, 5], 1, 2),
    ([2], 2, 1), ([5, 0], 0, 2), ([0, 5], 5, 2), ([-9], 137, 1),
])
def test_phase_failures_propagate_and_the_lease_spans_both_phases(
    tmp_path, monkeypatch, results, expected, calls,
):
    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "host.lock")
    monkeypatch.setenv("NORA_TEST_WAIT_SECONDS", "0")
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


def test_helper_subprocesses_do_not_depend_on_caller_cwd(tmp_path, monkeypatch, single_slot):
    monkeypatch.chdir(tmp_path)
    test_workers_retain_admission_after_controller_exit_and_reject_stale_generation(
        tmp_path, single_slot,
    )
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


def test_setup_plan_leaves_the_unstarted_pg_container_unmeasured(tmp_path):
    root, _ = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    conftest = root / "conftest.py"
    conftest.write_text(conftest.read_text() + textwrap.dedent("""
        import pytest

        @pytest.fixture(scope='session')
        def _pg_container():
            yield object()

        @pytest.fixture
        def pg_url():
            return 'postgresql://generated'
    """))
    (root / "test_generated.py").write_text(textwrap.dedent("""
        from pathlib import Path

        def test_pg_url(pg_url):
            assert pg_url == 'postgresql://generated'

        def test_it(_pg_container, pg_url):
            Path('body-ran').write_text('ran')
    """))

    normal = _pytest(root, "test_generated.py::test_pg_url")
    assert normal.returncode == 0, normal.stdout + normal.stderr
    normal_receipt, = (root / ".git").glob("nora-test-cost-*.json")
    normal_phase, = json.loads(normal_receipt.read_text())["phases"]
    assert normal_phase["selected_count"] == 1
    assert normal_phase["fixture_setups"] == {"pg_url": 1}
    result = _pytest(root, "--setup-plan", "test_generated.py::test_it")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "SETUP    S _pg_container" in result.stdout
    assert "SETUP    F pg_url" in result.stdout
    assert not (root / "body-ran").exists()
    receipt, = (path for path in (root / ".git").glob("nora-test-cost-*.json")
                if path != normal_receipt)
    phase, = json.loads(receipt.read_text())["phases"]
    assert phase["selected_count"] == 1
    assert phase["fixture_setups"] == {}
    assert phase["servers"] == []


def test_missing_block_write_entries_are_distinct_from_observed_zero(tmp_path):
    root, _ = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    conftest = root / "conftest.py"
    conftest.write_text(conftest.read_text() + textwrap.dedent("""
        from contextlib import nullcontext
        from types import SimpleNamespace

        import psycopg
        import pytest

        @pytest.fixture(params=[
            None,
            {"io_service_bytes_recursive": None},
            {"io_service_bytes_recursive": [{"op": "read", "value": 2048}]},
            {"io_service_bytes_recursive": [{"op": "write", "value": 0}]},
            {"io_service_bytes_recursive": [{"op": "write", "value": 8192}]},
        ])
        def _pg_container(request, monkeypatch):
            monkeypatch.setattr(psycopg, 'connect', lambda **kw: nullcontext(SimpleNamespace(
                execute=lambda query: SimpleNamespace(fetchone=lambda: (123, 4)),
            )))
            container = SimpleNamespace(
                id=str(request.param_index),
                stats=lambda *, stream, one_shot: {"blkio_stats": request.param},
            )
            yield SimpleNamespace(
                get_wrapped_container=lambda: container,
                get_container_host_ip=lambda: 'localhost',
                get_exposed_port=lambda port: 5432,
                username='generated', password='generated', dbname='postgres',
            )
    """))
    (root / "test_generated.py").write_text(
        "def test_it(_pg_container):\n    assert _pg_container.dbname == 'postgres'\n"
    )

    result = _pytest(root)

    receipt, = (root / ".git").glob("nora-test-cost-*.json")
    phase, = json.loads(receipt.read_text())["phases"]
    assert [(row["status"], row.get("block_write_bytes")) for row in phase["servers"]] == [
        ("no_entries", 0), ("no_entries", 0), ("no_entries", 0), ("ok", 0), ("ok", 8192),
    ]
    assert phase["outcome_counts"] == {"passed": 5}
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("jobs", "platform", "rc"), [
    (2, "darwin", 0),
    (1, "darwin", 2),
    (1, "linux", 0),
])
def test_vm_write_excess_is_reported_and_only_fails_an_exclusive_macos_job(
    tmp_path, monkeypatch, capsys, jobs, platform, rc,
):
    root, lock = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "LOCK_PATH", lock)
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("NORA_TEST_HOST_JOBS", str(jobs))
    monkeypatch.setenv("NORA_TEST_MAX_VM_WRITE_BYTES", "1024")
    samples = iter([{"status": "ok", "pid": 7, "bytes": value} for value in (512, 2560)])
    monkeypatch.setattr(pytest_cost, "vm_snapshot", lambda: next(samples))
    monkeypatch.setattr(pytest_cost.sys, "platform", platform)

    result = gate.main(["--workers", "0", str(root / "test_generated.py")])

    receipt, = (root / ".git").glob("nora-test-cost-*.json")
    document = json.loads(receipt.read_text())
    assert document["phases"][0]["outcome_counts"] == {"passed": 2}
    assert document["vm_writes"]["bytes"] == 2048
    message = capsys.readouterr().err
    assert "2048 bytes" in message
    assert ("warning" in message.lower()) == (rc == 0)
    assert result == rc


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


def test_junit_records_real_worker_ids_and_worker_local_order(tmp_path):
    import xml.etree.ElementTree as ET

    root, _ = _project(tmp_path)
    (root / "test_second.py").write_text("def test_second():\n    pass\n")
    report = root / "result.xml"
    result = _pytest(
        root, "-n", "2", "--dist", "loadfile", "-o", "junit_family=xunit1",
        f"--junitxml={report}", "test_generated.py", "test_second.py",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    cases = ET.parse(report).getroot().iter("testcase")  # noqa: S314 — local pytest report
    workers = {}
    for case in cases:
        properties = {prop.attrib["name"]: prop.attrib["value"]
                      for prop in case.findall("properties/property")}
        workers[case.attrib["name"]] = (
            properties.get("nora_worker"), properties.get("nora_worker_order"),
        )
    first, second = workers["test_it[0]"], workers["test_it[1]"]
    assert first[0] in {"gw0", "gw1"}
    assert [first, second] == [(first[0], "1"), (first[0], "2")]
    assert workers["test_second"] == ({"gw0": "gw1", "gw1": "gw0"}[first[0]], "1")


def test_gate_report_records_setup_skip_and_slow_setup_failure(tmp_path, monkeypatch, capfd):
    root, lock = _project(tmp_path)
    with (root / "conftest.py").open("a") as conftest:
        conftest.write(textwrap.dedent("""

            import pytest

            @pytest.hookimpl(wrapper=True)
            def pytest_runtest_makereport(item, call):
                report = yield
                report.duration = 0.250 if report.when == "setup" and report.failed else 0.0
                return report
        """))
    source = root / "tests/unit/test_setup.py"
    source.parent.mkdir(parents=True)
    collection_skip = source.with_name("test_collection_skip.py")
    collection_skip.write_text(
        'import pytest\npytest.skip("collection only", allow_module_level=True)\n'
    )
    source.write_text(textwrap.dedent("""
        import pytest

        @pytest.fixture
        def skip_setup():
            pytest.skip("collection skipped")

        @pytest.fixture
        def fail_setup():
            raise RuntimeError("failed in setup")

        def test_skip(skip_setup):
            pytest.fail("the call phase must not run")

        def test_error(fail_setup):
            pytest.fail("the call phase must not run")
    """))
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "LOCK_PATH", lock)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    reports = tmp_path / "reports"

    result = gate.main(["--junit-dir", str(reports), str(source.parent)])
    captured = capfd.readouterr()
    assert result == 1, captured.out + captured.err
    cases = ci_ledger.junit_cases((reports / "phase-0.xml").read_bytes())
    skipped = "tests/unit/test_setup.py::test_skip"
    failed = "tests/unit/test_setup.py::test_error"
    assert {(case.properties.get("nora_node"), case.outcome) for case in cases} == {
        (skipped, "skipped"), (failed, "failed"), (None, "skipped"),
    }
    assert ci_shards.fast_class([reports]) == {"fast": [skipped], "recorded": [failed, skipped]}


def test_gate_replay_executes_exact_nodes_in_manifest_order(tmp_path, monkeypatch):
    root, lock = _project(tmp_path)
    (root / "test_generated.py").write_text(textwrap.dedent("""
        triggered = False

        def test_a():
            assert triggered, 'recorded predecessor was not run first'

        def test_z():
            global triggered
            triggered = True

        def test_unselected():
            raise AssertionError('unselected test started')
    """))
    manifest = root / "replay"
    manifest.write_text("test_generated.py::test_z\ntest_generated.py::test_a\n")
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "LOCK_PATH", lock)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    assert gate.main(["--replay", str(manifest)]) == 0


@pytest.mark.parametrize("index", [0, 1])
def test_complete_shard_preserves_directory_fixtures(tmp_path, monkeypatch, pytestconfig, index):
    from scripts import ci_shards

    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text("pytest_plugins = ['scripts.pytest_gate']\n")
    parent = tmp_path / "suite"
    nested = parent / "integration"
    nested.mkdir(parents=True)
    for package in (parent, nested):
        (package / "__init__.py").touch()
    (nested / "conftest.py").write_text(textwrap.dedent("""
        import pytest

        @pytest.fixture
        def harness():
            return "generated"
    """))
    shards = []
    for shard in range(2):
        files = [
            nested / f"test_first_{shard}.py",
            parent / f"test_root_{shard}.py",
            nested / f"test_last_{shard}.py",
        ]
        for path in files:
            path.write_text(
                "def test_scope(harness):\n    assert harness == 'generated'\n"
                if path.parent == nested else "def test_root():\n    assert True\n"
            )
        shards.append([path.relative_to(tmp_path).as_posix() for path in files])

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("SHARDS", json.dumps(shards))
    monkeypatch.setenv("NORA_TEST_MAX_WORKERS", "2")
    _, generation = pytestconfig.stash[gate._LEASE]
    monkeypatch.setenv("_NORA_PYTEST_GENERATION", generation)

    assert ci_shards.run_shard(index) == 0
    reports = tmp_path / "complete-result"
    assert (reports / "pytest-exit").read_text() == "0"
    assert set(json.loads((reports / ci_shards.DURATIONS).read_text())) == set(shards[index])
