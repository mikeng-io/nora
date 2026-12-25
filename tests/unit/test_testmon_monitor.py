"""The record holds, for every test, the code it ran and no other."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

from tests.unit.test_fixture_record import run_mini_record

ROOT = Path(__file__).resolve().parents[2]


def _recorded(repo: Path, tests: str) -> dict[str, dict[str, set[str]]]:
    """By test and file, the functions the record of these generated tests holds."""
    (repo / "test_calls.py").write_text(textwrap.dedent(tests))
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.testmon_monitor", "--testmon"],
        cwd=repo, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode in (0, 1), result.stdout + result.stderr

    from testmon.process_code import Module, blob_to_checksums

    ran: dict[str, dict[str, set[str]]] = {}
    with sqlite3.connect(repo / ".testmondata") as db:
        for test, file, blocks in db.execute(
            "SELECT e.test_name, f.filename, f.method_checksums FROM test_execution e "
            "JOIN test_execution_file_fp x ON x.test_execution_id = e.id "
            "JOIN file_fp f ON f.id = x.fingerprint_id",
        ):
            if not (repo / file).is_file():
                continue
            module = Module((repo / file).read_text())
            names = {checksum: block.name for block, checksum in
                     zip(module.blocks, module.checksums, strict=True)}
            # testmon adds the file's top level, which it names "unknown", to every test.
            ran.setdefault(test.partition("::")[2], {})[file] = {
                names[one] for one in blob_to_checksums(blocks)} - {"unknown"}
    return ran


def test_a_line_an_earlier_test_ran_is_recorded_for_the_later_one_too(tmp_path):
    (tmp_path / "shared.py").write_text(
        "def used():\n    return 1\n\n\ndef in_a_thread():\n    return 2\n\n\n"
        "def after_a_failure():\n    return 3\n",
    )
    ran = _recorded(tmp_path, """
        from threading import Thread

        import shared

        def test_first():
            shared.used()
            shared.after_a_failure()
            assert False

        def test_second():
            shared.used()

        def test_third():
            thread = Thread(target=shared.in_a_thread)
            thread.start()
            thread.join()

        def test_fourth():
            shared.in_a_thread()
            shared.after_a_failure()
    """)
    assert {test: files["shared.py"] for test, files in ran.items()} == {
        "test_first": {"used", "after_a_failure"},
        "test_second": {"used"},
        "test_third": {"in_a_thread"},
        "test_fourth": {"in_a_thread", "after_a_failure"},
    }


def test_code_that_waits_while_the_recorder_starts_anew_is_recorded_when_it_goes_on(tmp_path):
    """testmon starts its recorder anew after a batch of tests, here after each two."""
    (tmp_path / "conftest.py").write_text(
        "from testmon import testmon_core\n\ntestmon_core.TEST_BATCH_SIZE = 2\n",
    )
    (tmp_path / "shared.py").write_text(
        "def cleaned():\n    return 1\n\n\ndef fixture():\n    yield\n    cleaned()\n\n\n"
        "def steps():\n    yield 1\n    yield 2\n\n\n"
        "def closed():\n    try:\n        yield\n    finally:\n        print()\n",
    )
    ran = _recorded(tmp_path, """
        import pytest

        import shared

        steps, closed = shared.steps(), shared.closed()
        fixture = pytest.fixture(scope="module", autouse=True)(shared.fixture)

        def test_first():
            next(steps), next(closed)

        @pytest.mark.parametrize("number", range(4))
        def test_between(number):
            pass

        def test_goes_on():
            next(steps)

        def test_last():
            closed.close()
    """)
    assert ran["test_between[3]"].get("shared.py", set()) == set()
    assert ran["test_goes_on"]["shared.py"] == {"steps"}
    assert ran["test_last"]["shared.py"] == {"closed", "fixture", "cleaned"}


def test_code_behind_a_greenlet_switch_is_not_booked_to_the_file_that_called_it(tmp_path):
    """SQLAlchemy's async engine switches greenlets in the middle of a call. coverage's C tracer
    then wrote the lines of the one file into the record of the other."""
    never = "def never():\n" + "    print()\n" * 30 + "\n\n"  # Where a misplaced line would land.
    (tmp_path / "caller.py").write_text(
        "import greenlet\n\nimport library\n\n\n"
        "def call():\n    child = greenlet.greenlet(library.work)\n    child.switch()\n"
        "    child.switch()\n    return 1\n\n\n" + never,
    )
    (tmp_path / "library.py").write_text(
        "import greenlet\n\n\n" + never + "def inner():\n"
        "    greenlet.getcurrent().parent.switch()\n    return 2\n\n\n"
        "def work():\n    inner()\n    return 3\n",
    )
    ran = _recorded(tmp_path, """
        import caller

        def test_call():
            assert caller.call() == 1
    """)
    assert ran["test_call"]["caller.py"] == {"call"}
    assert ran["test_call"]["library.py"] == {"inner", "work"}


def test_the_recorders_own_start_is_no_read_of_a_test(tmp_path, monkeypatch):
    """A read that no test owns makes the whole record unusable, and every pull request run all."""
    (tmp_path / "monitor.py").write_text((ROOT / "scripts/testmon_monitor.py").read_text())
    (tmp_path / "test_reads.py").write_text("def test_nothing():\n    pass\n")
    for name in ("pyproject.toml", "uv.lock"):
        (tmp_path / name).touch()
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p monitor")
    assert not run_mini_record(tmp_path, testmon=True)["unattributed"]
