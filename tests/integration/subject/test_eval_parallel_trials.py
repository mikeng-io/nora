"""Parallel trials against generated PostgreSQL data and offline model responses."""

import asyncio
import hashlib
import importlib
import itertools
import json
import multiprocessing
import os
import signal
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest
import sqlalchemy as sa
from aiohttp import web

from evals.case import DocumentSeed, Replay, Seed, Stimulus, Window, World
from evals.checkpoint import Checkpoint, checkpoint_database, save_checkpoint
from evals.outcome import ERROR, PASS, UNKNOWN
from evals.parallel_trials import prepare_case, run_case
from evals.receipt import RecordedTrial, _judge_cohort, _trial_row
from evals.report_html import _load_run
from evals.runner_cli import OfflineRun, run_main
from nora.domain.run_budget import RunBudget
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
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
    judged,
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

pytestmark = pytest.mark.own_postgres  # compares the server's list of eval databases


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
        startup, = [r for r in stream if r["kind"] == "trial.startup"]
        assert startup["clone_seconds"] > 0 and startup["revocation_seconds"] > 0
        assert startup["seconds"] == pytest.approx(sum(
            value for key, value in startup.items() if key.endswith("_seconds")))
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
            counts, hashes = {}, {}
            for name in names:
                table = sa.table(name).alias("t")
                row = sa.cast(sa.func.to_jsonb(table.table_valued()), sa.Text)
                rows = sorted(await conn.scalars(sa.select(row).select_from(table)))
                counts[name] = len(rows)
                hashes[name] = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
            revision = await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            return counts, revision, await index_image(conn), hashes
    finally:
        await engine.dispose()


async def _checkpoint_case(source, saved, name):
    url = _sibling(source, saved[0])
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            request = (await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.id == saved[1]).values(mentions_json='["generated-self"]')
                .returning(MESSAGES))).mappings().one()
            graph_id = "item:019c0000-0000-7000-8000-000000000002"
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=request["unit"], kind="item", table_name="messages"))
            reply = dict(request)
            del reply["id"]
            reply.update(graph_id=graph_id, sender_id="generated-self", ts=CUT_MS + 65_000,
                         is_nora=1, body="Generated reply", platform_message_id="saved-msg-2",
                         delivery_status="sent")
            reply_id = await conn.scalar(sa.insert(MESSAGES).values(reply).returning(MESSAGES.c.id))
    finally:
        await engine.dispose()
    # A disposable local fixture only. Neither measured path publishes a checkpoint.
    await save_checkpoint(source, url, name, Checkpoint(
        "generated-build", "prefix", CUT_MS, CUT_MS + 1_000, "generated-run"))
    scenario = case((
        Stimulus("wait", window=Window(until_ms=CUT_MS + 30_000)),
        Stimulus("ask", message=Replay(saved[1], replace_reply=reply_id)),
    ), (), world=World({}, {}, {}, {}),
        seed=Seed(documents=(DocumentSeed(UUID(int=13), "Generated plan", "Generated text"),)))
    return replace(scenario, from_checkpoint=name)


@pytest.mark.parametrize("checkpoint", [False, True], ids=["cut", "checkpoint"])
async def test_prepared_clone_matches_an_independently_restored_trial(
    clean_pg_url, saved, tmp_path, name, checkpoint, monkeypatch,
):
    if checkpoint:
        scenario = await _checkpoint_case(clean_pg_url, saved, name)
    else:
        scenario = ASK
        await _add_cut_rows(clean_pg_url, saved)
    runner = _runner(clean_pg_url, saved, tmp_path)
    runner.spec = replace(runner.spec,
                          overrides={**runner.spec.overrides, "documents.enabled": True})
    obtain = importlib.import_module("nora.subject.obtain")
    monkeypatch.setattr(obtain, "monotonic", itertools.count(step=0.1).__next__)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            template, prepared = await prepare_case(runner, scenario, stack)
            url = await stack.enter_async_context(sandbox_database(
                clean_pg_url, template=template, disconnect_template=False,
                name=RegisteredTemplates(stack).database_name(clean_pg_url)))
            worker = runner.for_clone(prepared, url)
            independent = _runner(clean_pg_url, saved, tmp_path)
            independent.spec = runner.spec

            async def snapshot(subject):
                cursor = evidence.cursor()
                spec, bridge, _, start, _ = await subject.setup(scenario, stack)
                async with subject.open_subject(scenario, spec, bridge, start) as (_, clock, *_):
                    now = clock()
                events = evidence.since(cursor)
                restored, = [r for r in events if r["kind"] == "index.restored"]
                inherited = [{k: v for k, v in r.items() if k not in {
                    "order", "event_id", "case_id", "run_id", "trace_id", "span_id", "time_ns",
                    "inherited_from_preparation",
                }} for r in events if r["kind"] in {
                    "trial.checkpoint", "window.hidden_recorded_deliveries", "seeded"}]
                return (await _snapshot(spec.database_url), restored["kinds"], bridge.handles,
                        now, inherited)

            # The clone opens instantly. The independent build repeats preparation time.
            monkeypatch.setattr(obtain, "monotonic", lambda: 0.0)
            shared = await snapshot(worker)
            monkeypatch.setattr(obtain, "monotonic", itertools.count(step=0.1).__next__)
            rebuilt = await snapshot(independent)
            counts, revision, image, hashes = shared[0]
            assert revision and hashes == rebuilt[0][3]
            if checkpoint:
                assert counts["messages"] == 0 and counts["documents"] == 1
                assert shared[2] == {ROOM[0]: "generated-self"}
                assert len(shared[4]) == 3
            else:
                assert counts[TAG_DEBOUNCE_STATE.name] == 0
                assert image.rows and shared[1]["messages"]["owed"] == 1
            assert shared[3] == rebuilt[3]
            assert shared == rebuilt


async def _add_cut_rows(clean_pg_url, saved):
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


class _JudgeOutage(GeneratedModel):
    def __init__(self):
        super().__init__()
        self.entered = multiprocessing.get_context("spawn").Barrier(2, timeout=20)

    async def __call__(self, request):
        if (await request.json())["model"] == self.judge_model:
            return web.Response(status=503)
        if await asyncio.to_thread(self.entered.wait):
            await asyncio.Event().wait()
        return await super().__call__(request)


async def test_judge_outage_stops_active_and_queued_siblings(clean_pg_url, saved, tmp_path):
    runner = _runner(clean_pg_url, saved, tmp_path)
    runner.concurrency = 2
    runner.model = _JudgeOutage()
    scenario = case((say("ask"),), (judged("ask"),))
    before = await _eval_databases(clean_pg_url)
    with evidence_run(tmp_path) as evidence:
        async with asyncio.timeout(35):
            results = await run_case(runner, scenario, [1, 2, 3])
    assert [(t.verdict, t.unmeasured) for t in results] == [
        (UNKNOWN, "judge_unavailable:503")] * 3, [t.error for t in results]
    assert sum(len(t.judgments) for t in results) == 1
    assert runner.budget.requests == 3  # Two subjects already sent, one judge.
    assert sum(t.usage.get("requests") or 0 for t in results) == 3
    runner.budget.finished()
    # Results are reported in trial order, which can put the judge response last.
    records = [RecordedTrial(str(i), "generated", scenario, trial)
               for i, trial in enumerate(sorted(results, key=lambda t: len(t.judgments)))]
    assert _judge_cohort(records)["stopped"]["trial"] == "2"
    assert await _eval_databases(clean_pg_url) == before
    streams = [read_events(path) for path in evidence.path.parent.iterdir()]
    assert all(validate_events(stream)["status"] == PASS for stream in streams)
    measured = {r["case_id"]: r["result"]["verdict"] for stream in streams
                for r in stream if r["kind"] == "case_result"}
    assert len(measured) == 3 and measured == {t.case_id: UNKNOWN for t in results}


class _CrashOnce(GeneratedModel):
    def __init__(self):
        super().__init__()
        self.crashed = multiprocessing.get_context("spawn").Value("i", 0)

    async def __call__(self, request):
        with self.crashed.get_lock():
            crash = not self.crashed.value
            if crash:
                self.crashed.value = os.getpid()
        if crash:
            os.kill(os.getpid(), signal.SIGKILL)
        return await super().__call__(request)


@pytest.mark.parametrize("failure", ["crash", "drop"])
async def test_one_worker_failure_does_not_abort_its_sibling(
    clean_pg_url, saved, tmp_path, failure,
):
    runner = _runner(clean_pg_url, saved, tmp_path)
    before = await _eval_databases(clean_pg_url)
    dropped = []

    def fail_after_drop(conn, cursor, statement, parameters, context, many):
        if statement.startswith('DROP DATABASE IF EXISTS "nora_e6_trial_') and not dropped:
            dropped.append(statement)
            raise RuntimeError("generated drop failure")

    if failure == "crash":
        runner.model = _CrashOnce()
    else:
        sa.event.listen(sa.Engine, "after_cursor_execute", fail_after_drop)
    try:
        with evidence_run(tmp_path) as evidence:
            results = await run_case(runner, ASK, [1, 2])
    finally:
        if failure == "drop":
            sa.event.remove(sa.Engine, "after_cursor_execute", fail_after_drop)
    assert sorted(t.verdict for t in results) == [ERROR, PASS]
    assert await _eval_databases(clean_pg_url) == before
    runner.budget.finished()
    failed, = [t for t in results if t.verdict == ERROR]
    if failure == "crash":
        assert runner.budget.indeterminate_attempts == 1
        with pytest.raises(ProcessLookupError):
            os.killpg(runner.model.crashed.value, 0)
    else:
        assert dropped and "drop failed" in failed.error
        assert failed.usage["requests"] == 1
    events = [row for path in evidence.path.parent.iterdir() for row in read_events(path)]
    measured = {r["case_id"]: r["result"]["verdict"] for r in events
                if r["kind"] == "case_result"}
    assert measured == {t.case_id: t.verdict for t in results}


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
