"""The fixture recorder observes real pytest resolution and preserves that evidence."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from scripts.fixture_record import FixtureUsage, file_hash, merge_records
from scripts.testmon_record import dep_hash

ROOT = Path(__file__).resolve().parents[2]
_FIXTURE = ("conftest.py", "wrapper", "wrapper")
_RESOURCE = ("conftest.py", "resource", "resource")


def _write(repo: Path, path: str, content: str) -> None:
    (repo / path).write_text(dedent(content), encoding="utf-8")


@pytest.mark.parametrize("workers", [0, 2])
def test_recording_keeps_cached_dynamic_fixtures_and_finalization(tmp_path, workers):
    _write(tmp_path, "pyproject.toml", """
        [tool.pytest.ini_options]
        markers = ["excluded: omitted by the phase"]
    """)
    _write(tmp_path, "uv.lock", "")
    _write(tmp_path, "setup_work.py", "def work(): return 7\n")
    _write(tmp_path, "teardown_work.py", "def work(): return 8\n")
    _write(tmp_path, "conftest.py", """
        import pytest
        import setup_work
        import teardown_work

        @pytest.fixture(scope="session")
        def resource():
            result = setup_work.work()
            yield result
            teardown_work.work()

        @pytest.fixture(scope="session")
        def wrapper(request):
            name = "".join(("re", "source"))
            return request.getfixturevalue(name)
    """)
    for path in ("test_first.py", "test_second.py"):
        _write(tmp_path, path, "def test_value(wrapper): assert wrapper == 7\n")
    _write(tmp_path, "test_excluded.py", """
        import pytest

        @pytest.mark.excluded
        def test_deselected(wrapper):
            raise AssertionError("deselected")
    """)
    _write(tmp_path, "test_skipped.py", """
        import pytest

        @pytest.mark.skip
        def test_skipped(wrapper):
            raise AssertionError("skipped")
    """)

    target = tmp_path / "usage.json"
    result = subprocess.run(  # noqa: S603 — generated checkout and this interpreter
        [sys.executable, "-m", "pytest", "-n", str(workers), "--dist", "loadfile", "--testmon",
         "-p", "scripts.fixture_record", f"--fixture-usage-output={target}", "-m", "not excluded"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=25, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / ".testmondata").is_file()
    usage = FixtureUsage.read(target, dep_hash(tmp_path))
    conftest = file_hash(tmp_path / "conftest.py")
    assert usage.conftests == {"conftest.py": conftest}
    assert usage.fixtures[_RESOURCE] == (
        conftest,
        {path: file_hash(tmp_path / path)
         for path in ("conftest.py", "setup_work.py", "teardown_work.py")},
    )
    assert usage.tests.keys() == {
        "test_first.py", "test_second.py", "test_excluded.py", "test_skipped.py",
    }
    for path, (digest, fixtures) in usage.tests.items():
        assert digest == file_hash(tmp_path / path)
        assert _FIXTURE in fixtures
        if path in ("test_first.py", "test_second.py"):
            assert _RESOURCE in fixtures


def test_shards_reject_overlapping_files_and_union_fixture_execution(tmp_path):
    phase_1, phase_2, target = (tmp_path / name for name in ("first", "second", "merged"))
    first, second = FixtureUsage(), FixtureUsage()
    first.tests = {"test_first.py": ("1" * 64, {_FIXTURE})}
    first.fixtures = {_FIXTURE: ("a" * 64, {"setup_work.py": "b" * 64})}
    second.tests = {"test_second.py": ("2" * 64, {_FIXTURE})}
    second.fixtures = {_FIXTURE: ("a" * 64, {"teardown_work.py": "c" * 64})}
    first.write(phase_1, "key")
    second.write(phase_2, "key")

    merge_records((phase_1, phase_2), target, "key")
    result = FixtureUsage.read(target, "key")
    assert result.tests == first.tests | second.tests
    assert result.fixtures == {
        _FIXTURE: ("a" * 64, {"setup_work.py": "b" * 64, "teardown_work.py": "c" * 64}),
    }
    with pytest.raises(ValueError, match="Overlapping test files"):
        merge_records((phase_1, phase_1), target, "key")
    assert FixtureUsage.read(target, "key").encode("key") == result.encode("key")


def run_mini_record(
    repo: Path,
    *,
    workers: int = 0,
    testmon: bool = False,
    output: str = ".fixture-usage.json",
) -> dict:
    import json

    target = repo / output
    args = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "xdist.plugin",
        "-p",
        "scripts.fixture_record",
        f"--fixture-usage-output={target}",
        "-n",
        str(workers),
    ]
    if testmon:
        args.extend(["-p", "testmon.pytest_testmon", "--testmon"])
    result = subprocess.run(  # noqa: S603 -- fixed runner and generated checkout
        args,
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(target.read_bytes())


_SCAN = (
    "list(root.rglob('*.py'))",
    "list(root.walk())",
    "list(os.walk(root))",
    "os.listdir(root)",
    "list(glob.iglob(str(root / '*.py')))",
)


@pytest.fixture
def mini_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    _write(repo, "pyproject.toml", "")
    _write(repo, "uv.lock", "")
    _write(repo, "data/target.py", "VALUE = 1")
    return repo


def _attributed(record, test="test_reads.py"):
    return record.get("reads", {}).get(test, [[], [], False])


@pytest.mark.parametrize("scan", _SCAN, ids=["rglob", "path-walk", "os-walk", "listdir", "iglob"])
def test_directory_reads_are_attributed(mini_repo, scan):
    _write(
        mini_repo,
        "test_reads.py",
        f"""
        import glob
        import os
        from pathlib import Path

        def test_scan():
            root = Path.cwd() / "data"
            {scan}
    """,
    )
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [["data"], [], False]
    assert not record["unattributed"]


@pytest.mark.parametrize("threaded", [False, True], ids=["open", "asyncio-to-thread"])
def test_file_reads_follow_the_call_context(mini_repo, threaded):
    read = "path.read_text()"
    if threaded:
        read = "asyncio.run(asyncio.to_thread(path.read_text))"
    _write(
        mini_repo,
        "test_reads.py",
        f"""
        import asyncio
        from pathlib import Path

        def test_read():
            path = Path("data/target.py")
            assert {read} == "VALUE = 1"
    """,
    )
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert not record["unattributed"]


def test_test_module_import_owns_its_listing(mini_repo):
    _write(
        mini_repo,
        "test_reads.py",
        """
        from pathlib import Path

        listed = list(Path("data").rglob("*.py"))

        def test_listed():
            assert listed
    """,
    )
    _write(mini_repo, "test_other.py", "def test_other(): pass")
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [["data"], [], False]
    assert _attributed(record, "test_other.py") == [[], [], False]
    assert not record["unattributed"]


def test_session_fixture_reads_reach_all_consumers(mini_repo):
    _write(
        mini_repo,
        "conftest.py",
        """
        import pytest
        from pathlib import Path

        @pytest.fixture(scope="session")
        def files():
            yield list(Path("data").iterdir())
            assert Path("data/target.py").read_text()
    """,
    )
    for test in ("test_reads.py", "test_other.py"):
        _write(mini_repo, test, "def test_files(files): assert files")
    record = run_mini_record(mini_repo)
    assert (
        _attributed(record)
        == _attributed(record, "test_other.py")
        == [
            ["data"],
            ["data/target.py"],
            False,
        ]
    )
    assert not record["unattributed"]


@pytest.mark.parametrize(
    "call",
    [
        'subprocess.run(["git", "ls-files"], cwd=Path.cwd(), check=False)',
        'subprocess.run([sys.executable, "-c", "pass"], check=True)',
        'list(os.fwalk("data"))',
        'fd = os.open("data", os.O_RDONLY); os.listdir(fd); os.close(fd)',
        'fd = os.open("data", os.O_RDONLY); list(os.scandir(fd)); os.close(fd)',
        "pid = os.fork()\n    if pid == 0: os._exit(0)\n    assert os.waitpid(pid, 0)[1] == 0",
        (
            'child = multiprocessing.get_context("fork").Process(target=int)\n'
            "    child.start()\n    child.join()\n    assert child.exitcode == 0"
        ),
        *(
            [
                "pid, fd = os.forkpty()\n    if pid == 0: os._exit(0)\n"
                "    assert os.waitpid(pid, 0)[1] == 0\n    os.close(fd)"
            ]
            if hasattr(os, "forkpty")
            else []
        ),
    ],
    ids=[
        "git-ls-files",
        "inherited-cwd",
        "fwalk",
        "listdir-fd",
        "scandir-fd",
        "fork",
        "multiprocessing-fork",
        *(["forkpty"] if hasattr(os, "forkpty") else []),
    ],
)
def test_owned_processes_and_opaque_listings_cover_the_repo(mini_repo, call):
    _write(
        mini_repo,
        "test_reads.py",
        dedent("""
        import multiprocessing
        import os
        import subprocess
        import sys
        from pathlib import Path

        def test_opaque_read():
    """)
        + "    "
        + call,
    )
    record = run_mini_record(mini_repo)
    assert _attributed(record)[2] is True
    assert not record["unattributed"]


def test_xdist_worker_creation_and_probes_are_runner_io(mini_repo):
    _write(
        mini_repo,
        "test_reads.py",
        """
        from pathlib import Path
        def test_scan():
            assert Path("data/target.py").read_text()
    """,
    )
    record = run_mini_record(mini_repo, workers=2, testmon=True)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert not record["unattributed"]


@pytest.mark.parametrize("runner", [True, False], ids=["cost-receipt", "other-command"])
def test_session_finish_ignores_only_the_named_runner_command(mini_repo, runner):
    command = (
        ["git", "rev-parse", "--absolute-git-dir"]
        if runner
        else ["git", "rev-parse", "--is-inside-work-tree"]
    )
    _write(
        mini_repo,
        "conftest.py",
        f"""
        import subprocess
        def pytest_sessionfinish():
            subprocess.run({command!r}, capture_output=True, check=False)
    """,
    )
    _write(
        mini_repo,
        "test_reads.py",
        """
        from pathlib import Path
        def test_read():
            assert Path("data/target.py").read_text()
    """,
    )
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert record["unattributed"] == ({} if runner else {"subprocess.Popen": 1})


def test_process_from_a_thread_without_context_is_unattributed(mini_repo):
    _write(
        mini_repo,
        "test_reads.py",
        """
        import subprocess
        import sys
        from threading import Thread

        def test_thread():
            helper = Thread(target=subprocess.run, args=([sys.executable, "-c", "pass"],))
            helper.start()
            helper.join()
    """,
    )
    record = run_mini_record(mini_repo)
    assert record.get("unattributed") == {"subprocess.Popen": 1}
    assert _attributed(record) == [[], [], False]


def test_conftest_import_reads_cover_only_their_subtree(mini_repo):
    (mini_repo / "nested").mkdir()
    _write(
        mini_repo,
        "conftest.py",
        """
        from pathlib import Path
        assert Path("data/target.py").read_text()
    """,
    )
    _write(
        mini_repo,
        "nested/conftest.py",
        """
        from pathlib import Path
        assert list(Path("data").iterdir())
    """,
    )
    for test in ("test_reads.py", "nested/test_other.py"):
        _write(mini_repo, test, "def test_ok(): pass")
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert _attributed(record, "nested/test_other.py") == [["data"], ["data/target.py"], False]
    assert not record["unattributed"]


def test_runner_and_generated_io_are_excluded(mini_repo):
    for path in (".pytest_cache", "__pycache__", "complete-result"):
        (mini_repo / path).mkdir()
        _write(mini_repo, f"{path}/input", "runner output")
    for path in (".testmondata", ".fixture-usage.json", ".coverage", "coverage.xml"):
        _write(mini_repo, path, "runner output")
    # The recorder appends to its configured output, so use the default exclusion
    # as a read target and publish this mini-suite to a separate path.
    _write(
        mini_repo,
        "test_reads.py",
        """
        from pathlib import Path

        def test_outputs():
            for name in (".pytest_cache/input", "__pycache__/input", "complete-result/input",
                         ".testmondata", ".coverage", "coverage.xml", ".fixture-usage.json"):
                assert Path(name).read_text() == "runner output"
            Path("data/generated").write_text("generated")
            assert Path("data/generated").read_text() == "generated"
            Path("data/target.py").write_text("updated")
            assert Path("pyproject.toml").read_text() == ""
    """,
    )
    record = run_mini_record(mini_repo, output="output.json")
    assert _attributed(record) == [[], ["pyproject.toml"], False]
    assert not record["unattributed"]


def test_daemon_read_during_the_next_test_is_unattributed(mini_repo):
    _write(
        mini_repo,
        "test_reads.py",
        """
        from pathlib import Path
        from threading import Event, Thread

        signal = Event()
        done = Event()

        def read_later():
            assert signal.wait(5)
            assert Path("data/target.py").read_text()
            done.set()

        def test_start():
            Thread(target=read_later, daemon=True).start()

        def test_release():
            signal.set()
            assert done.wait(5)
    """,
    )
    record = run_mini_record(mini_repo)
    assert record.get("unattributed") == {"open: data/target.py": 1}
    assert _attributed(record) == [[], [], False]


@pytest.mark.parametrize("parameter_root", [False, True], ids=["tmp-path", "parameter-root"])
def test_outside_scans_do_not_enter_the_repo_record(mini_repo, parameter_root):
    _write(
        mini_repo,
        "test_reads.py",
        f"""
        from pathlib import Path

        def scan(root):
            assert list(root.rglob("*.py"))

        def test_scan(tmp_path):
            (tmp_path / "test_generated.py").touch()
            {"scan(tmp_path)" if parameter_root else 'assert list(tmp_path.rglob("*.py"))'}
            assert Path("data/target.py").read_text()
    """,
    )
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert not record["unattributed"]
