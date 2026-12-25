"""The fixture recorder observes real pytest resolution and preserves that evidence."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from scripts.fixture_record import _ARGUMENT_READ_PROGRAMS, FixtureUsage, file_hash, merge_records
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
    assert usage.fixture_functions[_RESOURCE] == {
        ("conftest.py", "resource"), ("setup_work.py", "work"), ("teardown_work.py", "work"),
    }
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
    first.fixture_functions = {_FIXTURE: {("setup_work.py", "work")}}
    second.fixture_functions = {_FIXTURE: {("teardown_work.py", "work")}}
    second.tests = {"test_second.py": ("2" * 64, {_FIXTURE})}
    second.fixtures = {_FIXTURE: ("a" * 64, {"teardown_work.py": "c" * 64})}
    first.write(phase_1, "key")
    second.write(phase_2, "key")

    merge_records((phase_1, phase_2), target, "key")
    result = FixtureUsage.read(target, "key")
    assert result.tests == first.tests | second.tests
    assert result.fixture_functions == {
        _FIXTURE: {("setup_work.py", "work"), ("teardown_work.py", "work")},
    }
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
    return record["reads"][test][:3]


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


@pytest.mark.parametrize(("program", "start", "argument", "listed", "opened"), [
    pytest.param("redis-server", "popen", "'target.py'", [], ["data/target.py"], id="redis-server"),
    pytest.param("ffmpeg", "popen", "'--input=target.py'", [], ["data/target.py"], id="ffmpeg"),
    pytest.param("ffprobe", "outside_cwd", "absolute_input", [], ["data/target.py"], id="ffprobe"),
    pytest.param("ffmpeg", "popen", "outside_input", [], [], id="outside-path"),
    pytest.param("ffmpeg", "popen", "'.'", ["data"], [], id="directory"),
    pytest.param(
        "ffmpeg", "posix_spawn", "'data/target.py', 'data'", ["data"], ["data/target.py"],
        id="posix-spawn",
    ),
    pytest.param("ffmpeg", "spawn", "'data/target.py'", [], ["data/target.py"], id="spawn"),
    pytest.param("ffmpeg", "exec", "'data/target.py'", [], ["data/target.py"], id="exec"),
])
def test_argument_programs_record_only_repo_paths(
    mini_repo, program, start, argument, listed, opened,
):
    executable = mini_repo.parent / program
    executable.symlink_to(shutil.which("true"))
    _write(mini_repo.parent, "private-argv-marker", "outside input")
    _write(mini_repo, "data/private-env-marker", "environment value only")
    start_program = {
        "popen": 'subprocess.run(argv, executable=program, cwd="data", env=env, check=True)',
        "outside_cwd": 'subprocess.run(argv, executable=program, cwd="..", env=env, check=True)',
        "posix_spawn": "assert os.waitpid(os.posix_spawn(program, argv, env), 0)[1] == 0",
        "spawn": "assert os.spawnve(os.P_WAIT, program, argv, env) == 0",
        "exec": 'with pytest.raises(FileNotFoundError): os.execve(missing_program, argv, env)',
    }
    _write(mini_repo, "test_reads.py", f"""
        import os
        import subprocess
        import pytest

        def test_start():
            program = {str(executable)!r}
            missing_program = {str(executable.parent / 'missing' / program)!r}
            absolute_input = {str(mini_repo / 'data/target.py')!r}
            outside_input = {str(executable.parent / 'private-argv-marker')!r}
            env = {{**os.environ, "PRIVATE_VALUE": {str(mini_repo / 'data/private-env-marker')!r}}}
            argv = ["custom-argv0", {argument}, "--input=missing-file"]
            {start_program[start]}
    """)
    record = run_mini_record(mini_repo)
    assert record["reads"]["test_reads.py"] == [listed, opened, False, []]
    assert not record["unattributed"]


@pytest.mark.parametrize("program", ["docker", "sh", "ffmpeg-static"])
def test_other_programs_and_wrappers_stay_repo_wide(mini_repo, program):
    executable = mini_repo.parent / ("ffmpeg" if program == "sh" else program)
    executable.symlink_to(shutil.which("true"))
    argv = ["sh", "-c", '"$1" data/target.py', "sh", str(executable)] if program == "sh" else [
        str(executable), "data/target.py",
    ]
    _write(mini_repo, "test_reads.py", f"""
        import subprocess

        def test_start():
            subprocess.run({argv!r}, check=True)
    """)
    record = run_mini_record(mini_repo)
    assert record["reads"]["test_reads.py"] == [
        [], [], True, [["subprocess.Popen", program, "", "test_reads.py"]],
    ]


def test_only_the_three_ruled_programs_read_arguments():
    assert {"redis-server", "ffmpeg", "ffprobe"} == _ARGUMENT_READ_PROGRAMS


def test_git_process_cause_names_its_program_and_starter(mini_repo):
    git = shutil.which("git")
    assert git is not None
    _write(mini_repo, "test_reads.py", f"""
        import subprocess

        def test_git():
            subprocess.run([{git!r}, "--version"], cwd=".", check=True)
    """)
    record = run_mini_record(mini_repo)
    assert record["reads"]["test_reads.py"][3] == [
        ["subprocess.Popen", "git", "", "test_reads.py"],
    ]


@pytest.mark.parametrize(("args", "invocation"), [
    (["-u", "-m", "child"], "-m child"),
    (["-mchild"], "-m child"),
    (["-W", "ignore", "child.py"], "data/child.py"),
    (["-c", "pass"], "-c"),
    (["../../outside.py"], ""),
], ids=["module", "attached-module", "script", "command", "outside-script"])
def test_python_process_cause_records_only_its_invocation_and_starter(
    mini_repo, args, invocation,
):
    _write(mini_repo, "data/child.py", "")
    if not invocation:
        _write(mini_repo.parent, "outside.py", "")
    _write(mini_repo, "work.py", f"""
        import os
        import subprocess
        import sys

        def start():
            subprocess.run(
                [sys.executable, *{args!r}, "private-argv-marker"], cwd="data",
                env={{**os.environ, "PRIVATE_VALUE": "private-env-marker"}}, check=True,
            )
    """)
    _write(mini_repo, "test_reads.py", "from work import start\ndef test_child(): start()")
    record = run_mini_record(mini_repo)
    written = (mini_repo / ".fixture-usage.json").read_text()
    assert "private-argv-marker" not in written
    assert "private-env-marker" not in written
    assert str(mini_repo.parent.resolve()) not in written
    if not invocation:
        assert "outside.py" not in written
    assert record["reads"]["test_reads.py"][3] == [
        ["subprocess.Popen", Path(sys.executable).name, invocation, "work.py"],
    ]


def test_fwalk_cause_names_its_event_and_starter(mini_repo):
    _write(mini_repo, "test_reads.py", """
        import os

        def test_walk():
            assert list(os.fwalk("data"))
    """)
    record = run_mini_record(mini_repo)
    assert ["os.fwalk", "", "", "test_reads.py"] in record["reads"]["test_reads.py"][3]


def test_process_outside_repo_leaves_no_repo_wide_mark_or_cause(mini_repo):
    _write(mini_repo, "test_reads.py", """
        import subprocess

        def test_inside():
            subprocess.run(["git", "--version"], cwd=".", check=True)

    """)
    _write(mini_repo, "test_outside.py", """
        import subprocess

        def test_outside(tmp_path):
            subprocess.run(["git", "--version"], cwd=tmp_path, check=True)
    """)
    record = run_mini_record(mini_repo)
    assert record["reads"]["test_reads.py"][2:] == [
        True, [["subprocess.Popen", "git", "", "test_reads.py"]],
    ]
    assert record["reads"]["test_outside.py"][2:] == [False, []]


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
    _write(mini_repo, "test_other.py", """
        import os

        def test_walk():
            assert list(os.fwalk("data"))
    """)
    record = run_mini_record(mini_repo, workers=2, testmon=True)
    assert record["reads"]["test_other.py"][2] is True
    assert ["os.fwalk", "", "", "test_other.py"] in record["reads"]["test_other.py"][3]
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
    events = record.get("unattributed", {})
    if runner:
        assert not events
    else:
        assert list(events.values()) == [1]
        assert re.fullmatch(r"subprocess\.Popen git at conftest\.py:\d+", next(iter(events)))


def test_process_from_a_thread_is_charged_to_its_starter(mini_repo):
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
    assert _attributed(record) == [[], [], True]
    assert not record["unattributed"]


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


def test_daemon_read_during_the_next_test_keeps_its_starter(mini_repo):
    _write(mini_repo, "shared.py", """
        from pathlib import Path
        from threading import Event

        signal = Event()
        done = Event()

        def read_later():
            assert signal.wait(5)
            assert Path("data/target.py").read_text()
            done.set()
    """)
    _write(mini_repo, "test_first.py", """
        from shared import read_later
        from threading import Thread

        def test_start():
            Thread(target=read_later, daemon=True).start()
    """)
    _write(mini_repo, "test_second.py", """
        from shared import signal, done

        def test_release():
            signal.set()
            assert done.wait(5)
    """)
    record = run_mini_record(mini_repo)
    assert _attributed(record, "test_first.py") == [[], ["data/target.py"], False]
    assert _attributed(record, "test_second.py") == [[], [], False]
    assert not record["unattributed"]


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


def test_threading_http_server_request_keeps_the_starter(mini_repo):
    _write(mini_repo, "test_reads.py", """
        import subprocess
        import sys
        from http.client import HTTPConnection
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path
        from threading import Thread

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                subprocess.run([sys.executable, "-c", "pass"], check=True)
                body = Path("data/target.py").read_bytes()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

        def test_request():
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    client = HTTPConnection(*server.server_address, timeout=5)
                    try:
                        client.request("GET", "/")
                        assert client.getresponse().read() == b"VALUE = 1"
                    finally:
                        client.close()
                finally:
                    server.shutdown()
                    thread.join()
    """)
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], True]
    assert not record["unattributed"]


def test_pool_reads_follow_each_submission_across_tests(mini_repo):
    _write(mini_repo, "conftest.py", """
        from concurrent.futures import ThreadPoolExecutor
        import pytest

        @pytest.fixture(scope="session")
        def pool():
            with ThreadPoolExecutor(max_workers=1) as executor:
                yield executor
    """)
    _write(mini_repo, "data/other.py", "VALUE = 2")
    for test, target in (("test_first.py", "target.py"), ("test_second.py", "other.py")):
        _write(mini_repo, test, f"""
            from pathlib import Path
            def test_submit(pool):
                assert pool.submit(Path("data/{target}").read_text).result(timeout=5)
        """)
    record = run_mini_record(mini_repo)
    assert _attributed(record, "test_first.py") == [[], ["data/target.py"], False]
    assert _attributed(record, "test_second.py") == [[], ["data/other.py"], False]
    assert not record["unattributed"]


@pytest.mark.parametrize("pool", [False, True], ids=["thread", "pool"])
def test_session_start_worker_has_no_owner(mini_repo, pool):
    work = (
        "with ThreadPoolExecutor() as pool: pool.submit(read).result(timeout=5)"
        if pool else "worker = Thread(target=read); worker.start(); worker.join()"
    )
    _write(mini_repo, "conftest.py", f"""
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from threading import Thread

        def read():
            assert Path("data/target.py").read_text()

        def pytest_sessionstart():
            {work}
    """)
    _write(mini_repo, "test_reads.py", "def test_ok(): pass")
    record = run_mini_record(mini_repo)
    assert list(record.get("unattributed", {}).values()) == [1]
    assert re.fullmatch(r"open at conftest\.py:\d+", next(iter(record["unattributed"])))
    assert _attributed(record) == [[], [], False]


def test_thread_carries_owner_and_leaves_other_contextvars_alone(mini_repo):
    _write(mini_repo, "test_reads.py", """
        from contextvars import ContextVar
        from pathlib import Path
        from threading import Thread

        unrelated = ContextVar("unrelated", default="default")

        def test_thread():
            results = []
            def read():
                results.append((unrelated.get(), Path("data/target.py").read_text()))
            unrelated.set("caller")
            worker = Thread(target=read)
            worker.start()
            worker.join()
            assert results == [("default", "VALUE = 1")]
    """)
    record = run_mini_record(mini_repo)
    assert _attributed(record) == [[], ["data/target.py"], False]
    assert not record["unattributed"]


@pytest.mark.parametrize("workers", [0, 2])
def test_only_fully_deselected_files_are_recorded_as_deselected(mini_repo, workers):
    _write(mini_repo, "pyproject.toml", """
        [tool.pytest.ini_options]
        addopts = "-m 'not network'"
        markers = ["network: omitted"]
    """)
    skipped = dedent("""
        import pytest

        @pytest.mark.network
        def test_omitted(): pass
    """)
    _write(mini_repo, "test_omitted.py", skipped)
    _write(mini_repo, "test_mixed.py", skipped + "def test_kept(): pass\n")
    record = run_mini_record(mini_repo, workers=workers)
    assert record.get("deselected") == ["test_omitted.py"]
    assert set(record["tests"]) == {"test_omitted.py", "test_mixed.py"}
