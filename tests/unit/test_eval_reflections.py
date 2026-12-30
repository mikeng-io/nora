"""Past reflections chosen by a rule, played per arm and counted without a judge."""

# ruff: noqa: F811 - pytest resolves imported fixture names.
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from evals.arm import PlannedArm, arm_overrides
from evals.case import load_corpus
from evals.judge_lock import file_digest
from evals.plan import Plan
from evals.reflections import chosen, compared, corpus, table
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.metrics import Metrics
from nora.subject.past_reflections import PastReflection, StimulusKey
from tests.unit.test_eval_runner_cli import (
    _offline_startup_sweep,  # noqa: F401
    approved,
    declared_case,
    inputs_for,  # noqa: F401
    prepare,
    run,
)

ZONE = ZoneInfo("Asia/Hong_Kong")
DAY = datetime(2026, 9, 1, 4, 0, 0, 123_456, UTC)
ROOT = Path(__file__).parents[2]


def past(number: int, stimuli: int, at: datetime = DAY) -> PastReflection:
    return PastReflection(f"wake:{number:064x}", at, tuple(
        StimulusKey("item", f"item:{number}-{n}", "") for n in range(stimuli)))


def test_three_of_each_day_are_chosen_by_size_and_id_alone():
    day = [past(n, n) for n in range(1, 10)]
    next_day = [past(20, 5, DAY + timedelta(days=1))]
    picked = chosen(reversed([*day, *next_day]), ZONE)
    assert [(d, part) for d, part, _ in picked] == [
        ("2026-09-01", "small"), ("2026-09-01", "middle"), ("2026-09-01", "large"),
        ("2026-09-02", "small")]
    sizes = [len(one.keys) for _, _, one in picked]
    assert sizes[0] <= 3 < sizes[1] <= 6 < sizes[2]
    assert chosen([*day, *next_day], ZONE) == picked
    without = chosen([*day, *next_day], ZONE, {picked[0][2].pass_id})
    assert picked[0][2] not in [one for _, _, one in without] and len(without) == 4


@pytest.mark.parametrize(("start", "before"), [
    (DAY, DAY.replace(microsecond=123_000)),
    (DAY.replace(microsecond=123_000), DAY.replace(microsecond=122_000)),
], ids=["within a millisecond", "on a whole one"])
def test_a_chosen_reflection_is_a_case_that_runs_it_again(tmp_path, start, before):
    one = past(1, 2, start)
    document = corpus([("2026-09-01", "small", one)], name="past", room=("signal", "room"), k=2)
    path = tmp_path / "past.yaml"
    path.write_text(yaml.safe_dump(document))
    (case,) = load_corpus(path, trigger="@nora", identity_path=ROOT / "identity.example.toml").cases
    assert datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC) == before
    assert [s.reflection for s in case.stimuli] == [one.pass_id]
    assert case.expect == () and f"live={one.pass_id}" in case.tags


def finished(tool, operations, *statuses):
    return {"kind": "tool_finished", "tool": {"name": tool, "input": {"operations": operations}},
            "result": {"status": "success", "content": [{"text": json.dumps(
                {"status": "ok", "operations": [{"status": s} for s in statuses]})}]}}


@pytest.fixture
def played(tmp_path):
    request = {"tools": [{"function": {"name": "graph_propose"}}], "messages": [
        {"role": "system", "content": "s" * 7},
        {"role": "user", "content": [{"type": "text", "text": "u" * 90}]}]}
    events = [
        {"kind": "reflection.played", "pass_id": "wake:live", "stimuli": 3, "state": "closed",
         "unanswered": [{"trigger": "leftovers", "state": "released"}]},
        *({"kind": "event", "name": "nora.model.request", "attributes": {
            "nora.model.request.body": json.dumps(request)}} for _ in range(2)),
        finished("graph_propose", [{"op": "create_claim"}, {"op": "revise"}, {"op": "retire"},
                                   {"op": "create_claim"}],
                 "admitted", "admitted", "admitted", "refused"),
        finished("graph_commit", [
            {"op": "open", "rooms": ["room:1"], "trigger": {"kind": "time", "at": "2026-09-02"}},
            {"op": "open"}], "admitted", "refused"),
        {"kind": "tool_finished", "tool": {"name": "web_search", "input": {}}, "result": {}},
    ]
    stream = tmp_path / "run-one"
    stream.mkdir(mode=0o700)
    path = stream / "events.jsonl"
    path.write_text("".join(json.dumps({
        **row, "run_id": "run-one", "case_id": "c", "order": n, "event_id": f"e{n}"}) + "\n"
        for n, row in enumerate(events, 1)))
    path.chmod(0o600)
    (tmp_path / "receipt.json").write_text(json.dumps({"subject_sha": "head", "trials": [{
        "id": "2026-09-01_small@1/1", "case_id": "c", "error": None,
        "usage": {"input_tokens": 50, "output_tokens": 5}}]}))
    return tmp_path


def test_a_run_is_counted_beside_what_the_live_reflection_was_given(played):
    tags = {"2026-09-01_small": {"live": "wake:live"}}
    (row,) = compared({"live text": played}, tags, {"wake:live": {"chars": 100}})
    assert {key: row[key] for key in (
        "same", "stimuli", "unanswered", "system_chars", "prompt_chars", "apart", "steps",
        "input_tokens",
        "asked", "taken", "refused", "notes_written", "notes_revised", "notes_retired",
        "plans_opened", "silent", "look_ups", "plans")} == {
        "same": True, "stimuli": 3, "unanswered": 1, "system_chars": 7,
        "prompt_chars": 90, "apart": "-10.0 %",
        "steps": 2, "input_tokens": 50, "asked": 6, "taken": 4, "refused": 2,
        "notes_written": 1, "notes_revised": 1, "notes_retired": 1, "plans_opened": 1,
        "silent": False, "look_ups": {"web_search": 1}, "plans": ["2026-09-02 in room:1"]}
    shown = table([row])
    assert "| -10.0 % |" in shown and "room:1" not in shown


def test_an_arm_puts_its_instruction_among_the_checkouts_own(tmp_path):
    text = (ROOT / "nora/prompts/reflection/passes/wake.md").read_text()
    other = tmp_path / "wake.other.md"
    other.write_text(text + "\nGenerated last line.\n")
    arm = PlannedArm(instruction=file_digest(other), model="generated-model")
    overrides = arm_overrides(arm, other, root=ROOT, directory=tmp_path)
    assert overrides["dreamer.model"] == "generated-model"
    metrics = Metrics()
    mine = DreamerInstructions(overrides["dreamer.dir"], metrics=metrics).for_objective("wake")
    live = DreamerInstructions(
        ROOT / "nora/prompts/reflection", metrics=metrics).for_objective("wake")
    assert "Generated last line." in mine.text and "Generated last line." not in live.text


@pytest.mark.parametrize("change", ["text", "model", "missing"])
def test_a_run_refuses_an_arm_other_than_the_planned_one(tmp_path, inputs_for, capsys, change):
    inputs = inputs_for(declared_case("a"))
    text = tmp_path / "wake.md"
    text.write_text("planned")
    arm = ["--reflection-instruction", str(text), "--reflection-model", "generated-model"]
    assert prepare(inputs, "--config", str(inputs.config), *arm) == 0
    assert Plan.read(inputs.plan.read_bytes()).arm.model == "generated-model"
    approved(inputs)
    if change == "text":
        text.write_text("another")
    options = {"text": arm, "model": [*arm[:3], "another-model"], "missing": []}[change]
    assert run(inputs, options=options) == 2
    assert "is not the planned one" in capsys.readouterr().err
