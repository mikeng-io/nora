"""Search the rebuilt projection through the restored subject's real tool."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from evals import runner as runner_module
from evals.case import World
from evals.outcome import ERROR, PASS
from nora.infra.embedder import DIMENSIONS, fingerprint
from nora.infra.sql import create_sql_engine, graph_search_embed
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.schema import MESSAGES, ROW_HISTORY
from nora.subject.embedder_dependency import EMBEDDER_PATH, EmbedderDependency
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    JUDGE,
    ROOM,
    GeneratedModel,
    case,
    check,
    evidence_run,
    judged,
    runner,
    say,
)

pytestmark = pytest.mark.fresh_database
MODEL = "generated.gguf@123456789abc"
UNIT = "generated-unit"
GRAPH_ID = "generated-archived-message"
BODY = "The generated telescope has a copper lens."
VECTOR = [1.0, *([0.0] * (DIMENSIONS - 1))]


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


async def _source_message(url: str, *, later_edit: bool = False) -> None:
    prior = datetime.fromtimestamp((CUT_MS - 1_000) / 1000, UTC)
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(REGISTRY.insert().values(
                id=GRAPH_ID, unit=UNIT, kind="item", registered_at=prior, occurred_at=prior,
            ))
            await conn.execute(MESSAGES.insert().values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                ts=CUT_MS - 1_000, sender_id="+852111", person_id="miles_novak",
                body=BODY, is_nora=0, sender_name="Miles", unit=UNIT, graph_id=GRAPH_ID,
                origin_room=ROOM[1], identities=["miles_novak"],
                occurred_at=prior, asserted_at=prior, valid_from=prior,
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name.in_(["registry", "messages"]),
            ).values(recorded_at=prior))
        async with engine.begin() as conn:
            # A source that has only the newer text cannot supply the older vector.
            if later_edit:
                await conn.execute(MESSAGES.update().where(MESSAGES.c.graph_id == GRAPH_ID)
                                   .values(body="The generated telescope has a silver lens."))
            item, = await graph_search_embed.pick(conn, limit=2, now_ms=CUT_MS)
            assert await graph_search_embed.store(
                conn, item, vector=VECTOR, model=fingerprint(MODEL), now_ms=CUT_MS)
    finally:
        await engine.dispose()


def _search_trial(source, template, tmp_path):
    world = World(
        {EMBEDDER_PATH: "embedder"}, {"embedder": [
            {"method": "GET", "path": "/props", "response": {
                "status": 200, "json": {"model_path": "/models/generated.gguf"},
            }},
            {"method": "POST", "path": "/embedding", "response": {
                "status": 200, "json": [{"embedding": VECTOR}],
            }},
        ]}, {"signal": "up"}, {"signal": "generated-self"},
    )
    model = GeneratedModel(first_tool=("memory_search", {"query": "generated telescope"}))
    run = runner(source, template, model, tmp_path, overrides={
        "memory.index.embed": True, "memory.index.embedder_model": MODEL,
    })
    run.embedder = EmbedderDependency(fingerprint(MODEL))
    row = case((say("ask"),), (
        check("ask", "tools", all=["memory_search", "send_reply"]), judged("ask"),
    ), world=world)
    return run, row, model


async def test_memory_search_finds_a_restored_row(clean_pg_url, pg_template, tmp_path):
    await _source_message(clean_pg_url)
    run, row, model = _search_trial(clean_pg_url, pg_template, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(row)
        events = read_events(evidence.path)

    assert trial.verdict == PASS, trial
    results = [json.loads(msg["content"]) for body in model.requests if body["model"] != JUDGE
               for msg in body["messages"] if msg["role"] == "tool"]
    assert any(["item", GRAPH_ID] in result.get("keys", []) and BODY in result["rows"]
               for result in results), results
    # One query embedding crosses S7a; the restored row's vector costs no request.
    assert [(hit["method"], hit["path"]) for hit in row.world.http.request_log] == [
        ("GET", "/props"), ("POST", "/embedding"),
    ]
    summary, = [event["summary"] for event in events if event["kind"] == "index.restored"]
    assert summary.startswith("graph search index: 1 with a vector, 0 owed")
    judge, = [request for request in model.requests if request["model"] == JUDGE]
    assert "graph search index:" not in json.dumps(judge["messages"])


async def test_index_is_ready_at_composition_and_reused_for_the_same_anchor(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    await _source_message(clean_pg_url)
    run, row, _ = _search_trial(clean_pg_url, pg_template, tmp_path)
    real_obtain = runner_module.obtain
    vectors_at_composition = []

    async def observe_composition(spec):
        engine = create_sql_engine(spec.database_url)
        try:
            async with engine.connect() as conn:
                vectors_at_composition.append(await conn.scalar(
                    sa.select(GRAPH_SEARCH.c.embedding_model)
                    .where(GRAPH_SEARCH.c.graph_id == GRAPH_ID)
                ))
        finally:
            await engine.dispose()
        return await real_obtain(spec)

    monkeypatch.setattr(runner_module, "obtain", observe_composition)
    with evidence_run(tmp_path) as evidence:
        first = await run.run(row)
        second = await run.run(row)
        events = read_events(evidence.path)

    assert (first.verdict, second.verdict) == (PASS, PASS), (first, second)
    assert vectors_at_composition == [fingerprint(MODEL)] * 2
    built, reused = [event["summary"] for event in events if event["kind"] == "index.restored"]
    assert ", built in " in built
    assert ", reused in " in reused


async def test_a_refusing_index_errors_before_the_first_stimulus(
    clean_pg_url, pg_template, tmp_path,
):
    await _source_message(clean_pg_url, later_edit=True)
    run, row, model = _search_trial(clean_pg_url, pg_template, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(row)
        events = read_events(evidence.path)

    assert trial.verdict == ERROR and trial.error == "GraphIndexRefusedError", trial
    assert any(event["kind"] == "case_started" for event in events)
    assert not any(event["kind"] == "stimulus.started" for event in events)
    assert not model.requests
