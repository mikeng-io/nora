"""The complete run's per-test call cost: recorded from real pytest reports and merged once."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import ci_ledger, ci_shards

ROOT = Path(__file__).resolve().parents[2]
SLOW_FIXTURE_SECONDS = 0.2


@pytest.fixture(scope="module")
def report(tmp_path_factory) -> Path:
    """One xdist pytest run with the cost plugin over every phase outcome."""
    suite = tmp_path_factory.mktemp("suite")
    tests = suite / "tests"
    tests.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n")
    (suite / "conftest.py").write_text(textwrap.dedent(f"""
        import time

        import pytest

        @pytest.fixture
        def slow():
            time.sleep({SLOW_FIXTURE_SECONDS})

        @pytest.fixture
        def broken():
            raise RuntimeError("setup fails")

        @pytest.fixture
        def bad_teardown():
            yield
            raise RuntimeError("teardown fails")
    """))
    (tests / "test_cases.py").write_text(textwrap.dedent("""
        import pytest

        def test_passed():
            pass

        def test_failed():
            assert False

        @pytest.mark.skip
        def test_skipped_before_call():
            pass

        def test_setup_failed(broken):
            pass

        def test_skipped_in_body():
            pytest.skip("inside the body")

        @pytest.mark.xfail
        def test_xfailed():
            assert False

        @pytest.mark.xfail
        def test_xpassed():
            pass

        def test_teardown_failed(bad_teardown):
            pass

        def test_call_and_teardown_failed(bad_teardown):
            assert False

        def test_slow_fixture(slow):
            pass
    """))
    (tests / "test_other.py").write_text("def test_other():\n    pass\n")
    target = suite / "phase-0.xml"
    result = subprocess.run(  # noqa: S603 — generated suite and this interpreter
        [sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadfile",
         "-p", "scripts.pytest_cost", "-o", "junit_family=xunit1", f"--junitxml={target}"],
        cwd=suite, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True, text=True, timeout=25, check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    return target


def test_every_test_with_a_call_report_has_a_cost_and_no_other(report):
    assert set(ci_shards.call_costs([report])) == {
        f"tests/test_cases.py::test_{name}" for name in (
            "passed", "failed", "skipped_in_body", "xfailed", "xpassed", "teardown_failed",
            "slow_fixture", "call_and_teardown_failed",
        )
    } | {"tests/test_other.py::test_other"}


def test_a_slow_fixture_with_a_fast_body_records_the_body_time(report):
    cost = ci_shards.call_costs([report])["tests/test_cases.py::test_slow_fixture"]
    total = next(float(case.attrib["time"]) for case in ET.parse(report).iter("testcase")  # noqa: S314 — generated local report
                 if case.get("name") == "test_slow_fixture")
    assert 0 <= cost < SLOW_FIXTURE_SECONDS <= total


def test_a_call_and_teardown_failure_share_one_cost(report):
    node = "tests/test_cases.py::test_call_and_teardown_failed"
    files = {
        report.name: report.read_bytes(),
        ci_ledger.INVENTORY: (
            b'{"planned": ["tests/test_cases.py", "tests/test_other.py"], "deselected": []}'
        ),
    }
    cases, _ = ci_ledger.inventoried_cases(files)
    failures = [case for case in cases if case.node == node]
    assert [case.outcome for case in failures] == ["failed", "failed"]
    assert ["nora_call" in case.properties for case in failures] == [False, True]
    assert ci_shards.call_costs([report])[node] == float(failures[1].properties["nora_call"])


def _shard(directory: Path, cases: dict[str, str], *, cost: bool = True) -> Path:
    directory.mkdir()
    suite = ET.Element("testsuite")
    for node, outcome in cases.items():
        file, _, name = node.partition("::")
        case = ET.SubElement(suite, "testcase", file=file, name=name)
        if outcome != "passed":
            ET.SubElement(case, outcome)
        if cost:
            properties = ET.SubElement(case, "properties")
            ET.SubElement(properties, "property", name="nora_node", value=node)
            ET.SubElement(properties, "property", name="nora_call", value="0.25")
    (directory / "phase-0.xml").write_bytes(ET.tostring(suite))
    return directory


def test_a_two_shard_merge_keeps_every_test_once(tmp_path):
    first = _shard(tmp_path / "a", {"tests/unit/test_a.py::test_one": "passed"})
    second = _shard(tmp_path / "b", {"tests/unit/test_b.py::test_two": "failure"})
    assert ci_shards.merge_costs([first, second]) == {
        "tests/unit/test_a.py::test_one": 0.25, "tests/unit/test_b.py::test_two": 0.25,
    }


def test_a_test_reported_by_two_shards_is_rejected(tmp_path):
    first = _shard(tmp_path / "a", {"tests/unit/test_a.py::test_one": "passed"})
    second = _shard(tmp_path / "b", {"tests/unit/test_a.py::test_one": "passed"})
    with pytest.raises(ValueError, match="two shards"):
        ci_shards.merge_costs([first, second])


@pytest.mark.parametrize("outcome", ["passed", "failure"])
def test_a_called_test_without_a_cost_is_rejected(tmp_path, outcome):
    shard = _shard(tmp_path / "a", {"tests/unit/test_a.py::test_one": outcome}, cost=False)
    with pytest.raises(ValueError, match="no call cost"):
        ci_shards.merge_costs([shard])


@pytest.mark.parametrize("outcome", ["skipped", "error"])
def test_a_test_without_a_call_report_is_accepted_without_a_cost(tmp_path, outcome):
    called = _shard(tmp_path / "a", {"tests/unit/test_a.py::test_one": "passed"})
    uncalled = _shard(tmp_path / "b", {"tests/unit/test_b.py::test_two": outcome}, cost=False)
    assert ci_shards.merge_costs([called, uncalled]) == {"tests/unit/test_a.py::test_one": 0.25}
