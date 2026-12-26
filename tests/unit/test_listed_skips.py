"""A missing tool cannot take its tests along on a hosted machine without a word."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from scripts import listed_skips, pytest_gate

ROOT = Path(__file__).resolve().parents[2]


def _run(repo: Path, tests: str, *, workers: str = "0") -> str:
    (repo / "test_tools.py").write_text("import pytest\n" + textwrap.dedent(tests))
    return subprocess.run(  # noqa: S603 - pytest on a generated file
        [sys.executable, "-m", "pytest", "-q", "-rA", "-n", workers, "-p", "scripts.listed_skips"],
        cwd=repo, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True, text=True, timeout=60, check=False,
    ).stdout


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_skip_fails_unless_its_reason_is_listed(tmp_path, workers):
    out = _run(tmp_path, f"""
        @pytest.mark.skipif(True, reason="needs a tool")
        def test_marked(): ...

        def test_inside():
            pytest.skip("needs a tool")

        @pytest.mark.skipif(True, reason={listed_skips.LISTED[0]!r})
        def test_listed(): ...

        @pytest.mark.xfail(reason="known")
        def test_known():
            assert False

        def test_runs(): ...
    """, workers=workers)
    assert "1 failed, 1 passed, 1 skipped, 1 xfailed, 1 error" in out, out
    assert out.count("Skipped on a hosted machine: needs a tool.") >= 2, out


def test_a_file_that_skips_itself_fails_too(tmp_path):
    out = _run(tmp_path, 'pytest.skip("needs a tool", allow_module_level=True)')
    assert "1 error" in out and "Skipped on a hosted machine: needs a tool." in out, out


def test_every_phase_of_a_run_that_asks_for_it_has_the_rule(monkeypatch):
    commands = []
    monkeypatch.setattr(pytest_gate, "_run", lambda command, env: commands.append(command) or 0)
    targets = ["tests/unit/test_listed_skips.py", pytest_gate.TIMING_TESTS[0]]
    assert pytest_gate.main(["--listed-skips", *targets]) == 0
    assert len(commands) == 2
    assert all("scripts.listed_skips" in command for command in commands)


def test_both_kinds_of_hosted_shard_ask_for_it():
    source = (ROOT / "scripts/ci_shards.py").read_text()
    assert source.count('"scripts.pytest_gate"') == source.count('"--listed-skips"') == 2
