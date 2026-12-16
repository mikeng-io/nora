"""A media-search trial on an index whose media inputs were unreachable is never graded.

Its receipt row carries the per-kind index coverage, validity UNKNOWN and the reason;
its case stays unbound. Every input is generated and no database or model is reached.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from evals import runner_cli
from evals.outcome import PASS, UNKNOWN
from evals.plan import Plan
from evals.projection_schema import EvidenceItem, Projection
from evals.receipt import ReceiptDirectory, media_gap
from evals.runner import Runner, Trial
from nora.domain.run_budget import RunBudget
from nora.subject.eval_evidence import current
from nora.subject.obtain import SubjectSpec
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    GeneratedModel,
    case,
    check,
    declared_case,
    evidence_run,
    say,
)
from tests.integration.subject.eval_runner_support import (
    inputs_for as inputs_for,
)
from tests.unit.test_eval_runner_cli import SOURCE, prepare
from tests.unit.test_eval_runner_cli import _offline_startup_sweep as _offline_startup_sweep

_MEDIA_SHORT = {"graph_exchange": {"embedded": 3, "owed": 0, "given_up": 0, "input_unreachable": 0},
                "media_item": {"embedded": 0, "owed": 0, "given_up": 0, "input_unreachable": 2}}


@pytest.mark.parametrize(("route", "rolled_up", "verdict", "reason"), [
    ({"requires": ("media_search",)}, PASS, UNKNOWN, "media_input_unreachable"),
    ({"expect": (check("input", "tools", all=["media_search"]),)}, PASS, UNKNOWN,
     "media_input_unreachable"),
    # A judge's cannot_tell rolls up UNKNOWN: still marked, never a recorded non-pass.
    ({"requires": ("media_search",)}, UNKNOWN, UNKNOWN, "media_input_unreachable"),
    ({"expect": (check("input", "tools", all=["graph_search"]),)}, PASS, PASS, None),
], ids=["requires", "tools-route", "roll-up-unknown", "no-media-search"])
async def test_a_media_search_trial_on_unreachable_media_is_never_graded(
    tmp_path, inputs_for, route, rolled_up, verdict, reason,
):
    inputs = inputs_for(declared_case("a"))
    assert await asyncio.to_thread(prepare, inputs) == 0
    plan = Plan.read(inputs.plan.read_bytes())
    projection = Projection((), None, (), (), (), (), None, EvidenceItem("sp:final", ""), ())
    scenario = replace(case((say("input"),), (), name="a"), **route)

    class IndexedRunner(Runner):
        async def _restore(self, _scenario):
            current().record("index.restored", summary="generated", kinds=_MEDIA_SHORT)
            return Trial(rolled_up, (projection,))

    runner = IndexedRunner(
        source_url=SOURCE, subject=SubjectSpec("", tmp_path), model=GeneratedModel(),
        template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC), judge_model="generated-judge",
        budget=RunBudget(max_requests=20, max_output_tokens=1000),
    )
    with evidence_run(tmp_path):
        records, stopped = await runner_cli._execute(runner, [("generated", scenario, 1)], [])
    receipt = ReceiptDirectory(inputs.evidence).write(
        plan, records, restore_check="not_run", stopped=stopped)
    trial, = receipt["trials"]
    validity = PASS if reason is None else UNKNOWN
    assert (trial["execution"], trial["validity"], trial["behavior"]) == (PASS, validity, verdict)
    assert trial.get("validity_reason") == reason
    assert trial["index_coverage"] == _MEDIA_SHORT
    # An ungradeable trial neither passes nor fails its case.
    case_row, = receipt["cases"]
    statistics = (None, None) if reason else (True, True)
    assert (case_row["pass_at_k"], case_row["pass_hat_k"]) == statistics


@pytest.mark.parametrize(("media", "gap"), [
    ({"embedded": 288, "owed": 0, "given_up": 0, "input_unreachable": 0, "input_unusable": 39},
     False),
    ({"embedded": 18, "owed": 0, "given_up": 2, "input_unreachable": 0, "input_unusable": 39},
     True),
    ({"embedded": 288, "owed": 0, "given_up": 0, "input_unreachable": 1, "input_unusable": 0},
     True),
], ids=["unusable-only", "usable-coverage-low", "unreachable"])
def test_the_media_gap_reads_usable_coverage_and_never_counts_unusable_rows(media, gap):
    scenario = replace(case((say("input"),), (), name="a"), requires=("media_search",))
    assert media_gap(scenario, {"media_item": media}) is gap
