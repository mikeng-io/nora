"""Parallel trials against generated PostgreSQL data and offline model responses."""

import asyncio
import json
import multiprocessing
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from evals.checkpoint import checkpoint_database
from evals.outcome import ERROR, PASS
from evals.parallel_trials import prepare_case, run_case
from evals.receipt import RecordedTrial, _trial_row
from evals.report_html import _load_run
from evals.runner_cli import OfflineRun, run_main
from nora.domain.run_budget import RunBudget
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import MESSAGES, TAG_DEBOUNCE_STATE
from nora.subject.eval_evidence import read_events, validate_events
from nora.subject.sandbox import _sibling, sandbox_database
from nora.subject.sandbox_index import index_image
from nora.subject.sandbox_registration import RegisteredTemplates
from tests.builders import copy_example_config
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    ROOM,
    GeneratedModel,
    case,
    check,
    configure_live_models,
    declared_case,
    evidence_run,
    say,
)
from tests.integration.subject.eval_runner_support import (
    inputs_for as inputs_for,
)
from tests.integration.subject.test_eval_journey_runner import _CognitionModel
from tests.integration.subject.test_eval_plan_receipt import (
    _approve_plan,
    _eval_databases,
    _run_args,
)
from tests.integration.subject.test_eval_plan_receipt import model_upstream as model_upstream
from tests.integration.subject.test_eval_replay_checkpoint import (
    _OVERRIDES,
    _prefix,
)
from tests.integration.subject.test_eval_replay_checkpoint import (
    name as name,
)
from tests.integration.subject.test_eval_replay_checkpoint import (
    saved as saved,
)
from tests.integration.subject.test_eval_saved_database import _db_exists, _saved_runner

pytestmark = pytest.mark.fresh_database


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


def _runner(source, saved, tmp_path, requests=12):
    runner = _saved_runner(source, saved[0], GeneratedModel(), tmp_path)
    runner.spec = replace(runner.spec, config=copy_example_config(tmp_path))
    runner.budget = RunBudget(max_requests=requests, max_output_tokens=400_000)
    return runner


ASK = case((say("ask"),), (
    check("ask", "graph", no_open_intentions={"cites": "ask"}),
    check("ask", "outcome", **{"is": "delivered"}),
))


class _ConcurrentModel(GeneratedModel):
    def __init__(self):
        super().__init__()
        self.entered = multiprocessing.get_context("spawn").Barrier(3, timeout=20)

    async def __call__(self, request):
        await asyncio.to_thread(self.entered.wait)
        return await super().__call__(request)


async def test_parallel_trials_keep_their_own_graph_verdict_and_usage(
    clean_pg_url, saved, tmp_path,
):
    runner = _runner(clean_pg_url, saved, tmp_path)
    runner.model = _ConcurrentModel()
    before = await _eval_databases(clean_pg_url)
    with evidence_run(tmp_path) as evidence:
        results = await run_case(runner, ASK, [1, 2, 3])
        assert [t.verdict for t in results] == [PASS] * 3, [t.error for t in results]
        assert sum(t.usage["requests"] for t in results) == runner.budget.requests == 3
        assert len({t.case_id for t in results}) == 3
        assert sum(r["kind"] == "index.restored" for r in read_events(evidence.path)) == 1
    assert await _eval_databases(clean_pg_url) == before
    streams = [read_events(path) for path in evidence.path.parent.iterdir()
               if path != evidence.path]
    assert len(streams) == 3
    for n, result in enumerate(results, 1):
        row = _trial_row(RecordedTrial(f"generated@1/{n}", "generated", ASK, result))
        stream, = [rows for rows in streams if any(
            event["case_id"] == row["case_id"] for event in rows)]
        assert validate_events(stream)["status"] == PASS
        assert {r["case_id"] for r in stream if r["case_id"]} == {result.case_id}
        graph, = [r for r in stream if r["kind"] == "graph.check"]
        verdict, = [r for r in stream if r.get("name") == "evaluator TrialVerdict"
                    and r["kind"] == "span_finished"]
        measured, = [r for r in stream if r["kind"] == "case_result"]
        assert any(r.get("acquisition") == "registered_trial"
                   and r["case_id"] == result.case_id for r in stream)
        assert graph["case_id"] == verdict["case_id"] == measured["case_id"] == result.case_id
        assert graph["verdict"] == measured["result"]["verdict"] == row["behavior"]
        assert verdict["attributes"]["gen_ai.evaluation.explanation"] == "roll-up verdict PASS"
        assert any(r.get("name") == f"task_execution generated@1/{n}" for r in stream)


async def test_budget_exhaustion_drops_all_trial_databases(clean_pg_url, saved, tmp_path):
    runner = _runner(clean_pg_url, saved, tmp_path, requests=1)
    before = await _eval_databases(clean_pg_url)
    with evidence_run(tmp_path):
        trials = await run_case(runner, ASK, [1, 2])
    assert sum(trial.usage["requests"] or 0 for trial in trials) == runner.budget.requests == 1
    assert runner.budget.spent and "model requests" in runner.budget.spent
    assert any(trial.verdict == ERROR for trial in trials)
    assert await _eval_databases(clean_pg_url) == before


async def _snapshot(url):
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            names = await conn.run_sync(lambda sync: sa.inspect(sync).get_table_names())
            counts = {name: await conn.scalar(sa.select(sa.func.count()).select_from(
                sa.table(name))) for name in names}
            revision = await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            return counts, revision, await index_image(conn)
    finally:
        await engine.dispose()


async def test_prepared_clone_matches_an_independently_restored_trial(
    clean_pg_url, saved, tmp_path,
):
    engine = create_sql_engine(_sibling(clean_pg_url, saved[0]))
    try:
        async with engine.begin() as conn:
            future = CUT_MS + 60_000
            await conn.execute(sa.insert(TAG_DEBOUNCE_STATE).values(
                platform=ROOM[0], conversation_id=ROOM[1], last_allowed_at=future,
                updated_at=datetime.fromtimestamp(future / 1000, UTC)))
            m = MESSAGES.c
            await conn.execute(sa.insert(GRAPH_SEARCH).from_select(
                ["graph_id", "unit", "text", "lineage", "table_name"],
                sa.select(m.graph_id, m.unit, m.body, m.lineage, sa.literal("messages"))
                .where(m.id == saved[1])))
    finally:
        await engine.dispose()
    runner = _runner(clean_pg_url, saved, tmp_path)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            name, prepared = await prepare_case(runner, ASK, stack)
            url = await stack.enter_async_context(sandbox_database(
                clean_pg_url, template=name, disconnect_template=False,
                name=RegisteredTemplates(stack).database_name(clean_pg_url)))
            worker = runner.for_clone(prepared, url)
            independent = _runner(clean_pg_url, saved, tmp_path)

            async def snapshot(subject):
                cursor = evidence.cursor()
                spec, bridge, _, start, _ = await subject.setup(ASK, stack)
                async with subject.open_subject(ASK, spec, bridge, start):
                    pass
                restored, = [r for r in evidence.since(cursor) if r["kind"] == "index.restored"]
                return await _snapshot(spec.database_url), restored["kinds"]

            shared = await snapshot(worker)
            rebuilt = await snapshot(independent)
            counts, revision, image = shared[0]
            assert counts[TAG_DEBOUNCE_STATE.name] == 0 and revision
            assert image.rows and shared[1]["messages"]["owed"] == 1
            assert shared == rebuilt


class _WaitingModel(GeneratedModel):
    def __init__(self, started):
        super().__init__()
        self.started = started

    async def __call__(self, request):
        self.started.set()
        await asyncio.Event().wait()


async def test_cancelling_a_worker_drops_the_clone_and_prepared_copy(
    clean_pg_url, saved, tmp_path,
):
    runner = _runner(clean_pg_url, saved, tmp_path)
    runner.concurrency = 1
    started = multiprocessing.get_context("spawn").Event()
    runner.model = _WaitingModel(started)
    before = await _eval_databases(clean_pg_url)
    with evidence_run(tmp_path):
        running = asyncio.create_task(run_case(runner, ASK, [1, 2]))
        try:
            assert await asyncio.to_thread(started.wait, 30)
            assert len(await _eval_databases(clean_pg_url) - before) == 2
        finally:
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
    assert await _eval_databases(clean_pg_url) == before


async def test_approved_cli_joins_concurrent_subject_and_judge_calls_to_the_receipt(
    clean_pg_url, saved, inputs_for, model_upstream, monkeypatch,
):
    url, upstream, _ = model_upstream
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", clean_pg_url)
    inputs = inputs_for(declared_case("parallel", judge=True), k=2)
    configure_live_models(inputs.config, url)
    await _approve_plan(inputs, clean_pg_url, live=True, expected_upstream=url, max_requests=4)
    runner = OfflineRun(
        root=inputs.root, corpora=inputs.corpora, rubrics=inputs.rubrics,
        lock_path=inputs.lock_path, calibration_path=inputs.calibration,
        approvals_path=inputs.approvals)
    rc = await asyncio.to_thread(run_main, [
        *_run_args(inputs, clean_pg_url), "--saved-database", saved[0], "--concurrency", "2",
    ], offline=runner)
    path, = inputs.evidence.glob("run-*/receipt.json")
    receipt = json.loads(path.read_bytes())
    assert rc == 0
    assert len(upstream.requests) == receipt["usage"]["requests"] == 4
    report = _load_run(path.parent)
    assert not report.evidence_errors
    for row in receipt["trials"]:
        assert row["behavior"] == PASS and row["usage"]["requests"] == 2
        events = report.trials[row["corpus"], row["id"]]
        assert [e["case_id"] for e in events if e["kind"] == "transport_started"] == [
            row["case_id"], row["case_id"]]
    totals, = [e for stream in path.parent.glob("*/events.jsonl")
               for e in read_events(stream.parent) if e["kind"] == "run_budget_final"]
    assert totals["requests_used"] == 4
    assert totals["output_tokens_used"] == receipt["usage"]["output_tokens"]


async def test_passing_window_draws_do_not_publish_a_checkpoint(
    clean_pg_url, saved, name, tmp_path, evaluation_config,
):
    runner = _saved_runner(clean_pg_url, saved[0], _CognitionModel(), tmp_path,
                           overrides=_OVERRIDES)
    runner.spec = replace(runner.spec, config=evaluation_config)
    runner.budget = RunBudget(max_requests=24, max_output_tokens=400_000)
    runner.build_sha = "generated-build"
    with evidence_run(tmp_path):
        results = await run_case(runner, _prefix(name, saved[1]), [1, 2])
    assert [r.verdict for r in results] == [PASS, PASS], [r.error for r in results]
    assert not await _db_exists(clean_pg_url, checkpoint_database(name))
