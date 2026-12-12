"""Test identities and outcomes in real shard JUnit reports."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import ci_affected, ci_ledger, ci_shards, pytest_gate

ROOT = Path(__file__).resolve().parents[2]


def _shard(
    shard: Path, *cases: tuple[str, str], locations: dict[str, str] | None = None,
) -> Path:
    shard.mkdir()
    suite = ET.Element("testsuite", tests=str(len(cases)), errors="0", failures="0")
    locations = locations or {}
    for node, seconds in cases:
        file = locations.get(node, node.split("::", 1)[0])
        case = ET.SubElement(suite, "testcase", file=file, time=seconds)
        properties = ET.SubElement(case, "properties")
        ET.SubElement(properties, "property", name="nora_node", value=node)
    ET.ElementTree(suite).write(shard / "phase-0.xml")
    return shard


def test_fast_class_sums_a_nodes_junit_elements(tmp_path):
    boundary = "tests/unit/test_cases.py::test_boundary"
    fast = "tests/unit/test_cases.py::test_fast"
    shard = _shard(tmp_path / "shard", (boundary, "0.010"), (boundary, "0.090"), (fast, "0.099"))

    assert ci_shards.fast_class([shard]) == {"fast": [fast], "recorded": [boundary, fast]}


def test_fast_class_rejects_a_node_in_two_shards(tmp_path):
    case = ("tests/domain/test_cases.py::test_case", "0.01")
    shards = [_shard(tmp_path / "first", case), _shard(tmp_path / "second", case)]

    with pytest.raises(ValueError, match="Overlapping pytest node IDs in second"):
        ci_shards.fast_class(shards)


def test_fast_class_keeps_exact_ids_only_from_unit_and_domain(tmp_path):
    first = "tests/unit/nested/test_cases.py::TestFirst::test_it[a::b]"
    second = "tests/unit/nested/test_cases.py::TestSecond::test_it[a::b]"
    other = "tests/unit/nested/test_cases.py::TestFirst::test_it[c]"
    domain = "tests/domain/test_cases.py::test_rule"
    architecture = "tests/architecture/test_cases.py::test_rule"
    shard = _shard(
        tmp_path / "shard", (second, "0.02"), (domain, "0.02"), (first, "0.2"), (other, "0.02"),
        (architecture, "0.02"), ("tests/unitish/test_cases.py::test_rule", "0.02"),
        locations={
            domain: "tests/architecture/test_cases.py",
            architecture: "tests/unit/test_cases.py",
        },
    )

    assert ci_shards.fast_class([shard]) == {
        "fast": [domain, other, second],
        "recorded": [domain, first, other, second],
    }


def test_a_call_and_teardown_failure_keep_one_node_id(tmp_path, pytestconfig):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -p scripts.pytest_gate\n")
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
    _, generation = pytestconfig.stash[pytest_gate._LEASE]
    result = subprocess.run(  # noqa: S603 — generated suite and this interpreter
        [sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", str(tmp_path),
         "tests/test_cases.py", "tests/test_other.py"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": "",
                          "_NORA_PYTEST_GENERATION": generation},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr

    node = "tests/test_cases.py::test_call_and_teardown_failed"
    target = tmp_path / "phase-0.xml"
    files = {
        target.name: target.read_bytes(),
        ci_ledger.INVENTORY: (
            b'{"planned": ["tests/test_cases.py", "tests/test_other.py"], "deselected": []}'
        ),
    }
    cases, _ = ci_ledger.inventoried_cases(files)
    failures = [case for case in cases if case.node == node]
    assert [case.outcome for case in failures] == ["failed", "failed"]
    assert [case.properties.get("nora_node") for case in failures] == [node, node]


def test_shard_inventory_uses_the_collection_path_for_imported_tests(tmp_path):
    node = "tests/infra/test_stimuli.py::test_due"
    shard = _shard(
        tmp_path / "shard", (node, "0.01"), locations={node: "tests/infra/test_clock.py"},
    )
    files = {
        "phase-0.xml": (shard / "phase-0.xml").read_bytes(),
        ci_ledger.INVENTORY: b'{"planned": ["tests/infra/test_stimuli.py"], "deselected": []}',
    }
    cases, _ = ci_ledger.inventoried_cases(files)
    assert [case.node for case in cases] == [node]


def test_automatic_shard_inventory_keeps_artifact_cases_in_the_named_lane(tmp_path):
    named = "tests/infra/test_graph_query_acceptance.py"
    ordinary = "tests/infra/test_regular.py"
    for path in (named, ordinary):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("def test_collects(): pass\n")
    assert ci_shards.test_files(tmp_path) == [ordinary]
    assert ci_affected.expand([named, "tests/infra"], tmp_path) == [ordinary]


def test_shard_ledger_imports_before_python_dependencies_are_installed():
    result = subprocess.run(
        [sys.executable, "-S", "-c", "from scripts.ci_shards import NAMED_TEST_FILES"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
