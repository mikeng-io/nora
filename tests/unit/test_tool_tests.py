"""The slow tests of our own tools hold back only a change to their tool."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts import ci_affected, ci_plan, ci_shards, fixture_record, testmon_record, tool_tests
from scripts.ci_fast_tests import _RECORD
from tests.architecture.test_ci_release_eligibility import _release_repo
from tests.unit.test_ci_shards import _shard

ROOT = Path(__file__).resolve().parents[2]
EVAL = "tests/integration/subject/test_eval_runner.py"
CI = "tests/integration/test_pytest_gate.py"
NORA = "tests/unit/test_release_deployment.py"
FILES = (EVAL, CI, NORA)


@pytest.fixture
def repo(tmp_path):
    """The three files, where the evaluation's test borrows from a test that borrows from one."""
    for file in FILES:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text("def test_ok():\n    pass\n")
    (tmp_path / EVAL).write_text("from tests.integration.test_bridge import app\n")
    (tmp_path / "tests/integration/test_bridge.py").write_text("import tests.builders\n")
    return tmp_path


@pytest.mark.parametrize("selected", [FILES, (NORA,)], ids=["recorded", "not in the record"])
@pytest.mark.parametrize(("changed", "waiting"), [
    (["nora/memory/app/admission.py", "tests/infra/test_claim_parts.py"], {EVAL, CI}),
    (["evals/journey_graph.py"], {CI}),
    (["evals/README.md"], {EVAL, CI}),
    (["plugins/hk/nora_hk/evals/tool_selection.yaml"], {CI}),
    (["nora/subject/sandbox.py", "nora/memory/app/admission.py"], {CI}),
    (["scripts/ci_shards.py"], {EVAL}),
    (["nora/memory/app/admission.py", EVAL], {CI}),
    (["tests/integration/test_bridge.py"], {CI}),
    (["tests/builders.py"], {CI}),
    (["tests/other.py"], {EVAL, CI}),
], ids=["nora", "evaluation", "its page", "its data", "evaluated Nora", "scripts",
        "the test itself", "a test it borrows from",
        "a helper of that one", "a helper of no such test"])
def test_a_change_to_a_tool_runs_its_slow_tests_and_any_other_leaves_them_to_the_night(
    repo, selected, changed, waiting,
):
    files, night = tool_tests.settle(repo, selected, changed)
    assert files == sorted(set(FILES) - waiting)
    assert night == sorted(waiting & set(selected))


@pytest.mark.parametrize("changed", [["pyproject.toml"], []], ids=["every test", "unreadable"])
def test_a_change_that_selects_every_test_leaves_none_to_the_night(repo, changed):
    assert tool_tests.settle(repo, FILES, changed) == (sorted(FILES), [])


@pytest.mark.parametrize(("edit", "runs"), [("evals/case.py", True), ("nora/feature.py", False)])
def test_a_pull_requests_plan_follows_the_rule(tmp_path, edit, runs):
    base = dict.fromkeys(FILES, "def test_ok():\n    pass\n") | {edit: "VALUE = 1\n"}
    event = _release_repo(tmp_path, {edit: "VALUE = 2\n"}, base_over=base)
    event["pull_request"]["head"]["ref"] = "feature/tool"
    plan = ci_affected.plan(tmp_path, event, ci_affected.Sources(
        fetch_records=lambda repo: [], durations=lambda repo: dict.fromkeys(FILES, 9.0),
        select=lambda paths, repo: [NORA] if runs else [NORA, EVAL],
    ))
    assert sorted(file for shard in plan["shards"] for file in shard) == (
        [EVAL, NORA] if runs else [NORA])
    assert plan["night"] == ([] if runs else [EVAL])


def test_every_entry_names_tests_and_code_that_exist():
    files = ci_shards.test_files(ROOT)
    for tool in tool_tests.TOOLS:
        assert set(tool.tests) <= set(files)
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


@pytest.mark.parametrize("hosted", [{"tests/gone.py": 1, EVAL: 330}, None],
                         ids=["earlier times", "no answer from GitHub"])
def test_a_file_left_out_keeps_its_earlier_time_and_a_deleted_one_does_not(
    tmp_path, monkeypatch, capsys, hosted,
):
    ran = [f"tests/unit/test_{index}.py" for index in range(ci_shards.SHARDS)]
    for file in (*ran, EVAL):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).touch()

    def latest_durations(repo):
        if hosted is None:
            raise RuntimeError("no answer")
        (repo / ci_shards.DURATIONS).write_text(json.dumps({ran[0]: 9, **hosted}))

    (tmp_path / "shards").mkdir()
    for index, file in enumerate(ran):
        shard = _shard(tmp_path / f"shards/backend-acceptance-shard-{index}-1",
                       (f"{file}::test_ok", "0.5"))
        (shard / ci_shards.DURATIONS).write_text(json.dumps({file: 0.5}))
        (shard / "pytest-exit").write_text("0")
    monkeypatch.setattr(ci_shards, "latest_durations", latest_durations)
    monkeypatch.setattr(testmon_record, "merge", lambda repo, records: None)
    monkeypatch.setattr(testmon_record, "dep_hash", lambda repo: "key")
    monkeypatch.setattr(fixture_record, "merge_records", lambda paths, target, key: None)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.chdir(tmp_path)

    assert ci_plan._complete_cli(["merge", "shards"]) == 0

    kept = {} if hosted is None else {EVAL: 330}
    written = json.loads((tmp_path / ci_shards.DURATIONS).read_text())
    assert written == dict.fromkeys(ran, 0.5) | kept
    assert ("earlier times unavailable" in capsys.readouterr().out) is (hosted is None)
    fast = json.loads((tmp_path / _RECORD).read_text())
    assert fast["recorded"] == sorted(f"{file}::test_ok" for file in ran)


def test_the_step_that_merges_can_read_the_earlier_times():
    jobs = yaml.safe_load((ROOT / ".github/workflows/complete.yml").read_text())["jobs"]
    merge = next(step for step in jobs["complete-record"]["steps"] if step.get("id") == "merge")
    assert merge["env"]["GH_TOKEN"] == "${{ github.token }}"  # noqa: S105 - the expression
