"""Test identities and outcomes in real shard JUnit reports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import ci_affected, ci_ledger, ci_shards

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


def test_a_call_and_teardown_failure_keep_one_node_id(tmp_path):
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
    result = subprocess.run(  # noqa: S603 — generated suite and this interpreter
        [sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", str(tmp_path),
         "tests/test_cases.py", "tests/test_other.py"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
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


FLAKY = "tests/unit/test_flaky.py"


def _run_shard(root: Path, monkeypatch, again: str, count: int = 1) -> tuple[Path, list[dict]]:
    """Run a generated shard whose tests fail the first time; note what is kept before a retry."""
    tests = root / "tests/unit"
    tests.mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "conftest.py").write_text("pytest_plugins = ['scripts.pytest_gate']\n")
    (tests / "test_steady.py").write_text("def test_steady():\n    pass\n")
    (root / FLAKY).write_text(textwrap.dedent(f"""
        import os
        from pathlib import Path

        import pytest

        @pytest.mark.parametrize("index", range({count}))
        def test_flaky(index):
            seen = Path(f"seen-{{index}}")
            if not seen.exists():
                seen.touch()
                raise AssertionError("the first run fails")
            {again}
    """))
    monkeypatch.chdir(root)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("NORA_TEST_MAX_WORKERS", "2")
    monkeypatch.setenv("SHARDS", json.dumps([["tests/unit/test_steady.py", FLAKY]]))
    bundle = root / "complete-result"
    retries = []
    run = subprocess.run

    def watched(command, **options):
        if "--replay" in command:
            retries.append(_kept(root))
        return run(command, **options)

    monkeypatch.setattr(ci_shards.subprocess, "run", watched)
    assert ci_shards.run_shard(0) == 0
    assert (bundle / "pytest-exit").read_text() == "1"
    return bundle, retries


def _kept(root: Path) -> dict:
    """What the joined record reads of a shard, with the dependency record pytest wrote."""
    bundle = root / "complete-result"
    files = [root / ".testmondata", *(path for path in bundle.iterdir()
                                      if not path.name.startswith("retry-"))]
    return {**{str(path): path.read_bytes() for path in files},
            "fast": ci_shards.fast_class([bundle])}


@pytest.mark.parametrize(("again", "code", "red"), [
    ("return", "0", False),
    ("raise AssertionError('it fails again')", "1", True),
    ("pytest.skip('the fake runs nothing')", "0", True),
])
def test_a_shard_runs_its_failed_test_once_more_and_the_verdict_reads_it(
    tmp_path, monkeypatch, again, code, red,
):
    bundle, retries = _run_shard(tmp_path, monkeypatch, again)
    node = f"{FLAKY}::test_flaky[0]"

    assert (bundle / "retry-exit").read_text() == code
    cases = ci_ledger.junit_cases((bundle / "retry-phase-0.xml").read_bytes())
    assert [case.node for case in cases] == [node]
    assert retries == [_kept(tmp_path)]
    assert {path.name for path in bundle.iterdir()} >= {".testmondata", ci_shards.DURATIONS}

    reports = tmp_path / "backend-reports"
    reports.mkdir()
    bundle.rename(reports / "backend-acceptance-shard-0-1")
    attempts = ci_ledger.downloaded_attempts(reports, 1, sharded=True, count=1)
    verdict = ci_ledger.compare_attempts(attempts, {}, lambda _: True)
    assert (verdict.red, verdict.noise) == (({node}, set()) if red else (set(), {node}))


@pytest.mark.parametrize(("over", "retried"), [(0, True), (1, False)])
def test_a_shard_runs_only_a_few_failed_tests_once_more(tmp_path, monkeypatch, over, retried):
    count = ci_shards.MAX_SHARD_RETRY_NODES + over
    bundle, retries = _run_shard(tmp_path, monkeypatch, "return", count)
    assert len(retries) == int(retried)
    assert (bundle / "retry-exit").exists() is retried
    assert (bundle / "retry-phase-0.xml").exists() is retried


@pytest.mark.parametrize("code", [0, 1, 2])
def test_a_retry_that_dies_leaves_the_first_failure_alone(tmp_path, monkeypatch, code):
    bundle, retries = _run_shard(tmp_path, monkeypatch, f"os._exit({code})")
    assert len(retries) == 1
    assert not list(bundle.glob("retry-*"))
