"""The slow tests of our own tools hold back only a change to their tool."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import ci_shards, fixture_record, testmon_record, tool_tests
from scripts.ci_fast_tests import _RECORD
from tests.unit.test_ci_shards import _shard

ROOT = Path(__file__).resolve().parents[2]
EVAL = "tests/integration/subject/test_eval_runner.py"
CI = "tests/integration/test_pytest_gate.py"
NORA = "tests/unit/test_release_deployment.py"


@pytest.mark.parametrize(("changed", "night"), [
    (["nora/memory/app/admission.py", "tests/infra/test_claim_parts.py"], {EVAL, CI}),
    (["evals/journey_graph.py"], {CI}),
    (["nora/subject/sandbox.py", "nora/memory/app/admission.py"], {CI}),
    (["scripts/ci_shards.py"], {EVAL}),
    (["nora/memory/app/admission.py", EVAL], {CI}),
    (["tests/builders.py"], set()),
    (["pyproject.toml"], set()),
    ([], set()),
], ids=["nora", "evaluation", "evaluated Nora", "scripts", "the test itself", "a test helper",
        "every test", "unreadable change"])
def test_a_tools_slow_tests_wait_for_the_night_unless_the_change_can_be_their_fault(changed, night):
    assert tool_tests.left_to_the_night([EVAL, CI, NORA], changed) == night


def test_every_entry_names_tests_and_code_that_exist():
    files = ci_shards.test_files(ROOT)
    for tool in tool_tests.TOOLS:
        assert all(any(file.startswith(prefix) for file in files) for prefix in tool.tests)
        assert all((ROOT / path).is_dir() for path in tool.made_of)


@pytest.mark.parametrize(("event", "left_out"), [("push", {EVAL}), ("schedule", set())])
def test_the_run_a_release_waits_for_leaves_them_out_and_the_nightly_one_does_not(
    tmp_path, monkeypatch, event, left_out,
):
    files = {EVAL, *(f"tests/unit/test_{index}.py" for index in range(ci_shards.SHARDS))}
    for file in files:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).touch()
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    ci_shards.publish_plan(tmp_path)
    planned = json.loads((tmp_path / "output").read_text().split("shards=")[1])
    assert files - {file for shard in planned for file in shard} == left_out


def test_a_file_left_out_keeps_its_earlier_time_and_a_deleted_one_does_not(tmp_path, monkeypatch):
    ran = "tests/unit/test_ran.py"
    for file in (ran, EVAL):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).touch()
    (tmp_path / ci_shards.DURATIONS).write_text(json.dumps({ran: 9, EVAL: 330, "tests/gone.py": 1}))
    (tmp_path / "shards").mkdir()
    shard = _shard(tmp_path / "shards/backend-acceptance-shard-0-1", (f"{ran}::test_ok", "0.5"))
    (shard / ci_shards.DURATIONS).write_text(json.dumps({ran: 0.5}))
    (shard / "pytest-exit").write_text("0")
    monkeypatch.setattr(testmon_record, "merge", lambda repo, records: None)
    monkeypatch.setattr(testmon_record, "dep_hash", lambda repo: "key")
    monkeypatch.setattr(fixture_record, "merge_records", lambda paths, target, key: None)

    ci_shards.merge_shards(tmp_path / "shards", tmp_path, count=1)

    assert json.loads((tmp_path / ci_shards.DURATIONS).read_text()) == {ran: 0.5, EVAL: 330}
    assert json.loads((tmp_path / _RECORD).read_text())["recorded"] == [f"{ran}::test_ok"]
