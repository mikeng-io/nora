"""Test identities and outcomes in real shard JUnit reports."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from scripts import ci_ledger

ROOT = Path(__file__).resolve().parents[2]


def test_a_call_and_teardown_failure_keep_one_node_id(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tests / "test_cases.py").write_text(textwrap.dedent("""
        import pytest

        @pytest.fixture
        def bad_teardown():
            yield
            raise RuntimeError("teardown fails")

        def test_call_and_teardown_failed(bad_teardown):
            assert False
    """))
    (tests / "test_other.py").write_text("def test_other():\n    pass\n")
    target = tmp_path / "phase-0.xml"
    result = subprocess.run(  # noqa: S603 — generated suite and this interpreter
        [sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadfile",
         "-p", "scripts.pytest_cost", "-o", "junit_family=xunit1", f"--junitxml={target}"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True, text=True, timeout=25, check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr

    node = "tests/test_cases.py::test_call_and_teardown_failed"
    files = {
        target.name: target.read_bytes(),
        ci_ledger.INVENTORY: (
            b'{"planned": ["tests/test_cases.py", "tests/test_other.py"], "deselected": []}'
        ),
    }
    cases, _ = ci_ledger.inventoried_cases(files)
    failures = [case for case in cases if case.node == node]
    assert [case.outcome for case in failures] == ["failed", "failed"]
    assert {case.properties.get("nora_node") for case in failures} == {None, node}
