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
