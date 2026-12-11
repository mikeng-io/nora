"""The reflection plan binds its slice, room and key; `run` refuses what changed after approval."""

import hashlib
import json
from functools import partial

import pytest

from evals import runner_cli, templates_cli
from evals.approvals import ApprovalError, append_approval
from evals.plan import Plan, plan_main
from evals.reflection_replay import verified_plan
from tests.integration.subject.eval_runner_support import declared_case
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for
from tests.unit.test_eval_runner_cli import (
    CUT,
    SOURCE,
    source_cut,
)
from tests.unit.test_eval_runner_cli import (
    _offline_startup_sweep as _offline_startup_sweep,
)
from tests.unit.test_eval_runner_cli import run as corpus_run

ROOM = "signal:generated-room"
SLICE = ["--unit", "generated-unit", "--room", ROOM, "--wakes", "40",
         "--since", "2026-10-01T00:00:00+08:00", "--until", "2026-11-30T23:59:59+08:00",
         "--spike-until", "2026-10-03T00:00:00+08:00", "--stage-until", "2026-10-17T00:00:00+08:00"]


@pytest.fixture
def planned(tmp_path, inputs_for):
    inputs = inputs_for(declared_case("unused"))
    key = tmp_path / "key.jsonl"
    key.write_text('{"schema": 2}\n')
    argv = ["reflection", "--out", str(inputs.plan), "--source-url", SOURCE, *SLICE,
            "--key", str(key), "--max-requests", "400"]
    append_approval("reflection-key", hashlib.sha256(key.read_bytes()).hexdigest(),
                    path=inputs.approvals)
    assert plan_main(argv, root=inputs.root, corpora=inputs.corpora, lock_path=inputs.lock_path,
                     read_cut=source_cut, approvals_path=inputs.approvals) == 0
    inputs.key = key
    return inputs


def _digest(inputs) -> str:
    return hashlib.sha256(inputs.plan.read_bytes()).hexdigest()


async def _verify(inputs, read_cut=source_cut):
    return await verified_plan(
        inputs.plan.read_bytes(), source_url=SOURCE, key=inputs.key, read_cut=read_cut,
        approvals_path=inputs.approvals)


def test_reflection_plan_records_the_slice_and_binds_room_and_key_by_digest(planned):
    plan = json.loads(planned.plan.read_bytes())

    assert plan["reflection"] == {
        "unit": "generated-unit", "room_digest": hashlib.sha256(ROOM.encode()).hexdigest(),
        "since": "2026-10-01T00:00:00+08:00", "until": "2026-11-30T23:59:59+08:00",
        "spike_until": "2026-10-03T00:00:00+08:00", "stage_until": "2026-10-17T00:00:00+08:00",
        "wakes": 40,
        "key_digest": hashlib.sha256(planned.key.read_bytes()).hexdigest()}
    assert (plan["source_cut"], plan["budget"]["max_requests"], plan["corpora"]) == (
        CUT.model_dump(), 400, [])
    assert "generated-room" not in planned.plan.read_text()


async def test_reflection_plan_refuses_unapproved_or_stale_inputs(planned):
    with pytest.raises(ApprovalError, match="missing operator approval"):
        await _verify(planned)
    append_approval("plan", _digest(planned), path=planned.approvals)
    assert (await _verify(planned)).reflection == Plan.read(planned.plan.read_bytes()).reflection

    async def moved(_):
        return CUT.model_copy(update={"watermark_ms": CUT.watermark_ms + 1})

    with pytest.raises(ValueError, match="source cut changed"):
        await _verify(planned, read_cut=moved)
    planned.key.write_text('{"schema": 2, "edited": true}\n')
    with pytest.raises(ValueError, match="key changed"):
        await _verify(planned)


def test_a_corpus_run_refuses_a_reflection_plan(planned, capsys):
    append_approval("plan", _digest(planned), path=planned.approvals)

    assert corpus_run(planned) == 2
    assert "runs through the reflection replay" in capsys.readouterr().err


def test_templates_build_refuses_a_plan_without_corpora(planned, monkeypatch, capsys):
    monkeypatch.setattr(templates_cli, "OfflineRun",
                        partial(runner_cli.OfflineRun, corpora=planned.corpora))
    monkeypatch.setattr(templates_cli, "build",
                        partial(templates_cli.build, root=planned.root, read_cut=source_cut))

    rc = templates_cli.templates_main([
        "build", "--plan", str(planned.plan), "--source-url", SOURCE,
        "--config", str(planned.config), "--identity", str(planned.identity),
        "--policy", str(planned.policy), "--evidence-root", str(planned.evidence),
        "--no-production-watch",
    ])
    assert rc == 2
    assert "corpus plan" in capsys.readouterr().err
    assert not list(planned.evidence.glob("templates-*"))


def test_reflection_flags_need_the_reflection_selector(planned, capsys):
    argv = ["generated", "--out", str(planned.plan), "--source-url", SOURCE, "--wakes", "3"]

    assert plan_main(argv, root=planned.root, corpora=planned.corpora,
                     lock_path=planned.lock_path, read_cut=source_cut) == 2
    assert "need the `reflection` selector" in capsys.readouterr().err


@pytest.mark.parametrize("bounds", [
    ("2026-10-03T00:00:00+08:00", "2026-10-03T00:00:00+08:00"),  # spike and stage end together
    ("2026-10-17T00:00:00+08:00", "2026-10-03T00:00:00+08:00"),  # stage before spike
    ("2026-09-30T00:00:00+08:00", "2026-10-17T00:00:00+08:00"),  # spike before the slice starts
    ("2026-10-03T00:00:00+08:00", "2026-12-01T00:00:00+08:00"),  # stage after the slice ends
])
def test_reflection_plan_refuses_stage_bounds_out_of_order(planned, bounds, capsys):
    argv = ["reflection", "--out", str(planned.plan.with_name("out-of-order.json")),
            "--source-url", SOURCE, *SLICE, "--key", str(planned.key), "--max-requests", "400"]
    argv[argv.index("--spike-until") + 1], argv[argv.index("--stage-until") + 1] = bounds

    assert plan_main(argv, root=planned.root, corpora=planned.corpora,
                     lock_path=planned.lock_path, read_cut=source_cut,
                     approvals_path=planned.approvals) == 2
    err = capsys.readouterr().err
    assert "refusing to plan" in err and "approval" not in err
    assert not planned.plan.with_name("out-of-order.json").exists()
