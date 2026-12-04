"""Search the rebuilt projection through the restored subject's real tool."""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from evals.case import World
from evals.outcome import ERROR, PASS
from evals.plan import read_source_cut
from nora import memory as memory_area
from nora.infra.embedder import DIMENSIONS, fingerprint
from nora.infra.sql import create_sql_engine, graph_search_embed
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import MESSAGES, ROW_HISTORY
from nora.persons import load_persons
from nora.subject.embedder_dependency import EMBEDDER_PATH, EmbedderDependency
from nora.subject.eval_evidence import read_events
from nora.subject.sandbox import eval_host_lock, sandbox_database
from nora.subject.sandbox_registration import RegisteredTemplates
from tests.integration.subject.eval_runner_support import (
    ADA,
    CUT_MS,
    IDENTITY,
    JUDGE,
    POLICY,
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
MESSAGE_ID = 1
GRAPH_ID = item_graph_id("messages", (MESSAGE_ID,), UNIT)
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


async def _cut_before_registration(url, tmp_path):
    prior = datetime.fromtimestamp((CUT_MS - 1_000) / 1000, UTC)
    policy, identity = tmp_path / "policy.toml", tmp_path / "identity.toml"
    policy.write_text(POLICY, encoding="utf-8")
    identity.write_text(IDENTITY, encoding="utf-8")
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(MESSAGES.insert().values(
                id=MESSAGE_ID, platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", ts=CUT_MS - 1_000, created_at=prior.isoformat(),
                sender_id="+852111", person_id="miles_novak",
                body=BODY, is_nora=0, sender_name="Miles",
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name == "messages",
            ).values(recorded_at=prior))
        counts = await memory_area.wire.register_with_policy(
            engine, policy_path=policy, persons=load_persons(identity), channel_directory=None)
        assert counts["messages"].registered == 1
        async with engine.begin() as conn:
            registered_at = await conn.scalar(sa.select(ROW_HISTORY.c.recorded_at).where(
                ROW_HISTORY.c.table_name == "registry",
            ))
            assert registered_at > datetime.fromtimestamp(CUT_MS / 1000, UTC)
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
    await _cut_before_registration(clean_pg_url, tmp_path)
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


async def test_cutover_registration_restores_debrief_transcript_and_reuses_template(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    model = GeneratedModel()
    row = case((say("ask", ADA),), (
        check("ask", "outcome", **{"is": "silent:sender_not_allowed"}),
    ))
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    trial_urls = []

    await _cut_before_registration(clean_pg_url, tmp_path)
    async with AsyncExitStack() as stack:
        source_cut = await read_source_cut(clean_pg_url)
        templates = RegisteredTemplates(
            stack, source_cut=source_cut.model_dump_json(), code_sha="a" * 40)
        run = runner(clean_pg_url, pg_template, model, tmp_path, registered_templates=templates)
        drive = run._drive

        async def probe(case, driver, *args):
            trial_urls.append(driver.subject.database_url)
            engine = driver.subject.deps.audit._engine
            obligation = memory_area.DebriefObligation(
                UNIT, ":".join(ROOM), "generated-pass", "wake", None, cut,
                first_message_id=MESSAGE_ID, last_message_id=MESSAGE_ID,
            )
            try:
                rows = await memory_area.wire.debrief_store(engine).room_messages(obligation)
            except LookupError as exc:
                pytest.fail(str(exc))
            assert [item.id for item in rows] == [GRAPH_ID]
            async with engine.connect() as conn:
                message = (await conn.execute(sa.select(
                    MESSAGES.c.unit, MESSAGES.c.graph_id,
                ).where(MESSAGES.c.id == MESSAGE_ID))).one()
                assert tuple(message) == (UNIT, GRAPH_ID)
                assert await conn.scalar(sa.select(REGISTRY.c.kind).where(
                    REGISTRY.c.id == GRAPH_ID, REGISTRY.c.unit == UNIT,
                )) == "item"
            return await drive(case, driver, *args)

        monkeypatch.setattr(run, "_drive", probe)
        with evidence_run(tmp_path) as evidence:
            first = await run.run(row)
            assert first.verdict == PASS, first.error
            second = await run.run(row)
            events = read_events(evidence.path)

    assert second.verdict == PASS, second.error
    assert len(set(trial_urls)) == 2
    build, = [event for event in events if event["kind"] == "registration.restored"]
    assert build["cut"] == cut.isoformat()
    assert build["registered"]["messages"] == build["items"] == build["messages_with_unit"] == 1
    assert build["aggregates"] == 0
    assert build["seconds"] >= 0
    assert not model.requests


async def test_missing_discord_directory_errors_before_ingress(
    tmp_path, monkeypatch,
):
    monkeypatch.delenv("NORA_EVAL_DISCORD_CHANNELS", raising=False)
    model = GeneratedModel()
    run = runner("postgresql+asyncpg://127.0.0.1:1/never-opened", "", model, tmp_path)
    policy = (
        POLICY + '\n[[conversations]]\nplatform = "discord"\nguild = "100000000000000101"\n'
        'unit = "generated-discord"\nlabel = "Generated Guild"\npersons = "*"\n'
    )
    run.spec = replace(run.spec, policy=policy)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case((say("ask"),), ()))
        events = read_events(evidence.path)

    assert trial.verdict == ERROR
    assert trial.error == (
        "EvidenceError: cutover registration: Discord channel snapshot is missing a guild"
    )
    assert {"registration.restored", "stimulus.started"}.isdisjoint(
        event["kind"] for event in events)
    assert not model.requests


async def test_startup_sweep_preserves_connected_and_current_databases(clean_pg_url, pg_template):
    async with AsyncExitStack() as stack:
        current = RegisteredTemplates(stack)
        previous = RegisteredTemplates(stack)
        active = previous.database_name(clean_pg_url, registered=True)
        owned = current.database_name(clean_pg_url)
        active_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template, name=active))
        await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template, name=owned))
        engine = create_sql_engine(active_url)
        with eval_host_lock():
            try:
                async with engine.connect():
                    assert await current.sweep(clean_pg_url) == ()
            finally:
                await engine.dispose()
            assert await current.sweep(clean_pg_url) == (active,)


async def test_index_is_ready_before_ingress_and_reused_for_the_same_anchor(
    clean_pg_url, pg_template, tmp_path,
):
    await _source_message(clean_pg_url)
    model = GeneratedModel()
    run = runner(clean_pg_url, pg_template, model, tmp_path)
    row = case((say("ask"),), (check("ask", "tools", all=["send_reply"]),))
    with evidence_run(tmp_path) as evidence:
        first = await run.run(row)
        second = await run.run(row)
        events = read_events(evidence.path)

    assert (first.verdict, second.verdict) == (PASS, PASS), (first, second)
    relevant = [event for event in events
                if event["kind"] in {"index.restored", "stimulus.started"}]
    assert [event["kind"] for event in relevant] == ["index.restored", "stimulus.started"] * 2
    assert ", built in " in relevant[0]["summary"]
    assert ", reused in " in relevant[2]["summary"]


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
