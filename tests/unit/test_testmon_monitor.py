"""Every test's record holds the code it ran, also code an earlier test ran before it."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_a_line_an_earlier_test_ran_is_recorded_for_the_later_one_too(tmp_path):
    (tmp_path / "shared.py").write_text(
        "def used():\n    return 1\n\n\ndef in_a_thread():\n    return 2\n\n\n"
        "def after_a_failure():\n    return 3\n",
    )
    (tmp_path / "test_calls.py").write_text(
        "from threading import Thread\n\nimport shared\n\n\n"
        "def test_first():\n    shared.used()\n    shared.after_a_failure()\n    assert False\n\n\n"
        "def test_second():\n    shared.used()\n\n\n"
        "def test_third():\n    thread = Thread(target=shared.in_a_thread)\n"
        "    thread.start()\n    thread.join()\n\n\n"
        "def test_fourth():\n    shared.in_a_thread()\n    shared.after_a_failure()\n",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.testmon_monitor", "--testmon"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr

    from testmon.process_code import Module, blob_to_checksums

    module = Module((tmp_path / "shared.py").read_text())
    names = {checksum: block.name for block, checksum in
             zip(module.blocks, module.checksums, strict=True)}
    ran: dict[str, set[str]] = {}
    with sqlite3.connect(tmp_path / ".testmondata") as db:
        for test, blocks in db.execute(
            "SELECT e.test_name, f.method_checksums FROM test_execution e "
            "JOIN test_execution_file_fp x ON x.test_execution_id = e.id "
            "JOIN file_fp f ON f.id = x.fingerprint_id WHERE f.filename = 'shared.py'",
        ):
            # testmon adds the file's top level, which it names "unknown", to every test.
            ran[test.partition("::")[2]] = {
                names[one] for one in blob_to_checksums(blocks)} - {"unknown"}
    assert ran == {
        "test_first": {"used", "after_a_failure"},
        "test_second": {"used"},
        "test_third": {"in_a_thread"},
        "test_fourth": {"in_a_thread", "after_a_failure"},
    }
