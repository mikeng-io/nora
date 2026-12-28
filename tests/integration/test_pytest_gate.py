"""Test pytest phase ordering, subprocesses, and reports without Docker."""

from __future__ import annotations

import json
import os
import re
import shutil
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


def _project(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\nfrom scripts import pytest_gate\n"
        f"pytest_gate.PROJECT_ROOT = Path({str(tmp_path)!r})\n"
        "pytest_plugins = ['scripts.pytest_gate']\n"
    )
    (tmp_path / "test_generated.py").write_text(
        "from pathlib import Path\nimport pytest\n"
        "@pytest.mark.parametrize('attempt', [0, 1])\n"
        "def test_it(attempt):\n"
        "    Path(f'ran-{attempt}').write_text('ran')\n"
    )
    return tmp_path


def _pytest(
    root: Path, *args: str, cwd: Path | None = None,
    max_workers: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""}
    # The default cap is the subject unless a case sets the CI runner's override.
    env.pop("NORA_TEST_MAX_WORKERS", None)
    if max_workers is not None:
        env["NORA_TEST_MAX_WORKERS"] = max_workers
    return subprocess.run(  # noqa: S603 — this interpreter, generated pytest project
        [sys.executable, "-m", "pytest", "-q", *args], cwd=cwd or root,
        env=env, start_new_session=True,  # a shared session with the CI job can hang its exit
        capture_output=True, text=True, timeout=120,
    )


@pytest.mark.parametrize("workers", [None, "2", "3"])
def test_collection_reads_the_catalogue_without_starting_workers_or_tests(tmp_path, workers):
    root = _project(tmp_path)
    args = [] if workers is None else ["-n", workers]
    collected = _pytest(root, *args, "--collect-only")
    assert collected.returncode == 0, collected.stdout + collected.stderr
    assert "2 tests collected" in collected.stdout
    assert "bringing up nodes" not in collected.stdout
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


def test_interrupt_stops_the_actual_child():
    child = "import os, signal; print(os.getpid(), flush=True); signal.pause()"
    wrapper = subprocess.Popen(  # noqa: S603 — this interpreter, generated interrupt probe
        [sys.executable, "-c", textwrap.dedent("""
            import os, sys
            from scripts.pytest_gate import _run
            rc = _run([sys.executable, '-c', sys.argv[1]], dict(os.environ))
            sys.exit(rc)
        """), child],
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
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.communicate(timeout=5)
        if child_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


def test_raw_pytest_cannot_bypass_worker_cap_or_parallelize_timing_contracts(tmp_path):
    root = _project(tmp_path)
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


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "workers"])
def test_a_local_run_stops_at_the_cap_before_any_test_runs(tmp_path, monkeypatch, workers):
    root = _project(tmp_path)
    cap = gate.MAX_LOCAL_TESTS
    generated = root / "test_generated.py"
    source = generated.read_text()
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv(gate.LARGE_RUN_ENV, raising=False)

    generated.write_text(source.replace("[0, 1]", f"range({cap + 1})"))
    refused = _pytest(root, *workers)
    assert refused.returncode == 4, refused.stdout + refused.stderr
    message = refused.stdout + refused.stderr
    assert f"{cap + 1} tests selected" in message and f"{gate.LARGE_RUN_ENV}=1" in message
    assert not list(root.glob("ran-*"))
    assert _pytest(root, *workers, "--collect-only").returncode == 0
    narrowed = _pytest(root, *workers, "-k", "test_it and 7")
    assert narrowed.returncode == 0, narrowed.stdout + narrowed.stderr

    for name in (gate.LARGE_RUN_ENV, "CI"):
        with monkeypatch.context() as patch:
            patch.setenv(name, "1")
            assert _pytest(root, *workers).returncode == 0, name
    generated.write_text(source.replace("[0, 1]", f"range({cap})"))
    assert _pytest(root, *workers).returncode == 0


def test_timing_guard_and_default_targets_are_independent_of_caller_cwd(tmp_path, monkeypatch):
    root = _project(tmp_path / "checkout")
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
def test_phase_failures_propagate(monkeypatch, results, expected, calls):
    seen = []

    def run(command, env):
        seen.append(command)
        return results[len(seen) - 1]

    monkeypatch.setattr(gate, "_run", run)
    assert gate.main([]) == expected
    assert len(seen) == calls


@pytest.mark.parametrize("workers", [0, 2])
def test_failed_run_keeps_a_cost_receipt_without_double_counting_workers(tmp_path, workers):
    root = _project(tmp_path)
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


def test_a_test_that_ends_its_worker_is_named_and_the_run_ends(tmp_path):
    root = _project(tmp_path)
    # The two files with the most tests are given out first, one to each worker.
    more = "\ndef test_second(): ...\ndef test_third(): ...\n"
    (root / "test_a_crash.py").write_text(
        "import os, pathlib, signal, time\n\ndef test_crash():\n"
        "    while not pathlib.Path('began').exists():\n        time.sleep(0.01)\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n" + more
    )
    for name in "bcdefg":  # work that still waits when the worker is lost
        shutil.copy(root / "test_generated.py", root / f"test_{name}.py")
    (root / "test_a_long.py").write_text(
        "import pathlib, time\ndef test_long():\n"
        "    pathlib.Path('began').touch()\n    time.sleep(5)\n" + more)
    command, = gate.phases([str(root)], 2)
    result = _pytest(root, *command[4:], "-o", "still_running_seconds=1")
    assert result.returncode == 1, result.stdout + result.stderr
    _, crash, after = result.stdout.partition("crashed while running 'test_a_crash.py::test_crash'")
    assert crash, result.stdout
    running = r"still running after \d+ s: (\S+)"
    assert "test_a_long.py::test_long" in re.findall(running, result.stdout)
    assert "test_a_crash.py::test_crash" not in re.findall(running, after)
    assert "1 failed" in result.stdout


@pytest.mark.parametrize("lost", ["gw0", "gw"], ids=["one", "all"])
def test_a_worker_lost_before_it_has_a_test_leaves_no_green_run(tmp_path, lost):
    root = _project(tmp_path)
    (root / "test_loaded.py").write_text(
        "import os, signal\n"
        f"if os.environ.get('PYTEST_XDIST_WORKER', '').startswith({lost!r}):\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "def test_red():\n    assert False\n"
    )
    command, = gate.phases([str(root)], 2)
    result = _pytest(root, *command[4:])
    assert result.returncode not in (0, 5), result.stdout + result.stderr


def test_a_test_that_goes_on_is_named_while_it_runs(tmp_path):
    root = _project(tmp_path)
    (root / "test_long.py").write_text("import time\ndef test_long():\n    time.sleep(5)\n")
    result = _pytest(root, "-n", "2", "-o", "still_running_seconds=0.5")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "s: test_long.py::test_long" in result.stdout.partition("3 passed")[0]


def test_setup_plan_leaves_the_unstarted_pg_container_unmeasured(tmp_path):
    root = _project(tmp_path)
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
    root = _project(tmp_path)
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
        def _pg_container(request):
            # Read when the session ends, so no test's patch may own it.
            psycopg.connect = lambda **kw: nullcontext(SimpleNamespace(
                execute=lambda query: SimpleNamespace(fetchone=lambda: (123, 4)),
            ))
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
    assert [(row["status"], row.get("block_write_bytes"))
            for row in sorted(phase["servers"], key=lambda row: row["container_id"])] == [
        ("no_entries", 0), ("no_entries", 0), ("no_entries", 0), ("ok", 0), ("ok", 8192),
    ]
    assert phase["outcome_counts"] == {"passed": 5}
    assert result.returncode == 0, result.stdout + result.stderr


def test_vm_write_excess_warns_and_keeps_the_cost_receipt(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("NORA_TEST_MAX_VM_WRITE_BYTES", "1024")
    samples = iter([{"status": "ok", "pid": 7, "bytes": value} for value in (512, 2560)])
    monkeypatch.setattr(pytest_cost, "vm_snapshot", lambda: next(samples))

    result = gate.main(["--workers", "0", str(root / "test_generated.py")])

    receipt, = (root / ".git").glob("nora-test-cost-*.json")
    document = json.loads(receipt.read_text())
    assert document["phases"][0]["outcome_counts"] == {"passed": 2}
    assert document["vm_writes"]["bytes"] == 2048
    message = capsys.readouterr().err
    assert "2048 bytes" in message
    assert "warning" in message.lower()
    assert result == 0


@pytest.mark.parametrize("failure", [False, True])
def test_phase_reports_preserve_failures_and_do_not_overwrite_each_other(
    tmp_path, monkeypatch, failure,
):
    import xml.etree.ElementTree as ET

    root = _project(tmp_path / "project")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    timing = root / gate.TIMING_TESTS[0]
    timing.parent.mkdir(parents=True)
    timing.write_text(f"def test_timing():\n    assert {not failure!r}\n")
    monkeypatch.chdir(root)
    monkeypatch.setattr(gate, "PROJECT_ROOT", root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    reports = tmp_path / "results"
    rc = gate.main(["--workers", "0", "--junit-dir", str(reports),
                    str(root / "test_generated.py"), str(timing)])
    assert rc == int(failure)
    reports = sorted(reports.glob("*.xml"))
    assert len(reports) == 2
    receipt, = (root / ".git").glob("nora-test-cost-*.json")
    assert [phase["rc"] for phase in json.loads(receipt.read_text())["phases"]] == [0, rc]
    cases = [case for report in reports for case in ET.parse(report).iter("testcase")]  # noqa: S314 — generated local reports
    assert len(cases) == 3
    assert sum(case.find("failure") is not None for case in cases) == int(failure)


def test_junit_records_real_worker_ids_and_worker_local_order(tmp_path):
    import xml.etree.ElementTree as ET

    root = _project(tmp_path)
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


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "xdist-order"])
def test_the_longest_files_start_first_and_share_the_workers(tmp_path, monkeypatch, listed):
    import xml.etree.ElementTree as ET

    root = _project(tmp_path)
    for name, count in (("many", 8), ("some", 6), ("slow", 2)):
        (root / f"test_{name}.py").write_text(
            "import pytest\n"
            f"@pytest.mark.parametrize('n', range({count}))\n"
            "def test_it(n): pass\n"
        )
    monkeypatch.delenv(ci_shards.LONGEST_ENV, raising=False)
    if listed:
        monkeypatch.setenv(ci_shards.LONGEST_ENV, "test_slow.py\ntest_gone.py")
        with (root / "conftest.py").open("a") as conftest:
            conftest.write("from scripts import pytest_order\n"
                           "pytest_order.SPREAD = frozenset({'test_slow.py', 'test_gone.py'})\n")
    report = root / "result.xml"
    result = _pytest(root, "-n", "2", "--dist", "loadfile", "-o", "junit_family=xunit1",
                     f"--junitxml={report}", "test_many.py", "test_some.py", "test_slow.py")
    assert result.returncode == 0, result.stdout + result.stderr
    ran = []
    for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 — local pytest report
        found = {prop.attrib["name"]: prop.attrib["value"]
                 for prop in case.findall("properties/property")}
        ran.append((found["nora_node"], found["nora_worker"], found["nora_worker_order"]))
    assert len(ran) == len({node for node, *_ in ran}) == 16
    first = {(node, worker) for node, worker, order in ran if order == "1"}
    slow = {node for node, _ in first if node.startswith("test_slow.py")}
    assert len({worker for _, worker in first}) == 2
    assert slow == ({"test_slow.py::test_it[0]", "test_slow.py::test_it[1]"} if listed else set())


def test_every_file_shared_among_workers_exists():
    from scripts.pytest_order import SPREAD

    assert all((ROOT / file).is_file() for file in SPREAD)


def test_gate_report_records_setup_skip_and_slow_setup_failure(tmp_path, monkeypatch, capfd):
    root = _project(tmp_path)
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
    root = _project(tmp_path)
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
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    assert gate.main(["--replay", str(manifest)]) == 0


@pytest.mark.parametrize("index", [0, 1])
def test_complete_shard_preserves_directory_fixtures(tmp_path, monkeypatch, index):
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

    assert ci_shards.run_shard(index) == 0
    reports = tmp_path / "complete-result"
    assert (reports / "pytest-exit").read_text() == "0"
    assert set(json.loads((reports / ci_shards.DURATIONS).read_text())) == set(shards[index])
