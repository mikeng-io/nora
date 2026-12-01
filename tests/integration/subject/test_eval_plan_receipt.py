"""Run an approved plan through the restored subject and local model endpoint."""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest

from evals.approvals import append_approval
from evals.outcome import ERROR, FAIL, PASS
from evals.plan import plan_main, read_source_cut
from evals.runner_cli import OfflineRun, run_main
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import (
    GeneratedModel,
    declared_case,
)
from tests.integration.subject.eval_runner_support import (
    inputs_for as inputs_for,
)

pytestmark = pytest.mark.fresh_database


async def _run(inputs, source, template, *, max_requests=20):
    plan_argv = [
        "generated", "--out", str(inputs.plan), "--source-url", source,
        "--max-requests", str(max_requests), "--max-output-tokens", "400000",
    ]
    assert await asyncio.to_thread(plan_main, plan_argv, root=inputs.root, corpora=inputs.corpora,
                                   lock_path=inputs.lock_path) == 0
    append_approval("plan", hashlib.sha256(inputs.plan.read_bytes()).hexdigest(),
                    path=inputs.approvals)
    model = GeneratedModel()
    runner = OfflineRun(
        model=model, root=inputs.root, corpora=inputs.corpora, rubrics=inputs.rubrics,
        lock_path=inputs.lock_path, calibration_path=inputs.calibration,
        approvals_path=inputs.approvals, template=template)
    rc = await asyncio.to_thread(
        run_main,
        ["--plan", str(inputs.plan), "--source-url", source, "--config", str(inputs.config),
         "--identity", str(inputs.identity), "--policy", str(inputs.policy),
         "--evidence-root", str(inputs.evidence)], offline=runner)
    [receipt_path] = inputs.evidence.glob("run-*/receipt.json")
    [evidence] = receipt_path.parent.glob("*/events.jsonl")
    events = read_events(evidence.parent)
    started = [row["name"] for row in events if row["kind"] == "case_started"]
    stimuli = [row["input"]["text"] for row in events if row["kind"] == "stimulus.started"]
    return rc, json.loads(receipt_path.read_bytes()), model.requests, started, stimuli


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


@pytest.mark.parametrize("smoke_fails", [False, True], ids=["passes", "fails"])
async def test_smoke_runs_first_and_failure_stops_the_remaining_cases(
    inputs_for, clean_pg_url, pg_template, smoke_fails,
):
    cases = [
        declared_case("a-rest", judge=True),
        declared_case("z-smoke", smoke=True, outcome="silent:no_trigger" if smoke_fails
                      else "delivered"),
    ]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template)
    assert receipt["validity"] == {"restore_check": "not_run"}
    assert requests and requests[0]["model"] == "generated-subject"
    rows = [(row["id"], row["behavior"]) for row in receipt["trials"]]
    if smoke_fails:
        assert rc == 1 and rows == [("z-smoke@1/1", FAIL)]
        assert started == stimuli == ["z-smoke"]
        assert receipt["stopped"] == {"reason": "smoke_fail", "trial": "z-smoke@1/1"}
        assert all(row["model"] != "generated-judge" for row in requests)
    else:
        assert rc == 0 and rows == [("z-smoke@1/1", PASS), ("a-rest@1/1", PASS)]
        assert started == stimuli == ["z-smoke", "a-rest"]
        assert receipt["stopped"] is None
        assert receipt["usage"]["requests"] == len(requests)
        assert receipt["usage"]["input_tokens"] == 20 * len(requests)
        assert receipt["usage"]["output_tokens"] == 10 * len(requests)
        assert receipt["usage"]["db_read_ms"] is None


async def test_exhaustion_makes_every_remaining_trial_error(inputs_for, clean_pg_url, pg_template):
    cases = [declared_case("a"), declared_case("b"), declared_case("c")]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template, max_requests=1)
    assert rc == 1 and len(requests) == 1
    assert started == ["a", "b", "c"] and stimuli == ["a"]
    assert len(receipt["trials"]) == 3
    assert [(row["id"], row["execution"], row["behavior"]) for row in receipt["trials"][1:]] == [
        ("b@1/1", ERROR, ERROR), ("c@1/1", ERROR, ERROR)]
    assert receipt["usage"]["requests"] is None


async def test_a_failed_case_has_one_trial_even_with_budget_left(
    inputs_for, clean_pg_url, pg_template,
):
    cases = [declared_case("a", outcome="silent:no_trigger"), declared_case("b")]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template)
    assert started == stimuli == ["a", "b"] and receipt["stopped"] is None
    assert rc == 1 and [row["behavior"] for row in receipt["trials"]] == [FAIL, PASS]
    assert 1 < len(requests) < 20


async def test_source_cut_reads_database_name_revision_and_watermark(clean_pg_url):
    from sqlalchemy import text

    from nora.infra.sql import create_sql_engine

    before = await read_source_cut(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE alembic_version SET version_num = 'generated'"))
            await conn.execute(text(
                "INSERT INTO messages (platform, conversation_id, conversation_type, "
                "sender_id, sender_name, ts, body)"
                " VALUES ('signal', 'generated-room', 'group', 'generated-sender', "
                "'Generated', 42, 'sample')"
            ))
        after = await read_source_cut(clean_pg_url)
    finally:
        await engine.dispose()
    assert before.source == after.source == clean_pg_url.rsplit("/", 1)[1]
    assert before.alembic_head != after.alembic_head == "generated"
    assert before.watermark_ms == 0 and after.watermark_ms == 42
