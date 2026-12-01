"""The front-door runner against a real restored subject, a generated model and world."""

from __future__ import annotations

import pytest

from evals.case import Stimulus, World
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.runner_sdk import run_experiment
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import (
    ADA,
    CUT_MS,
    JUDGE,
    GeneratedModel,
    case,
    check,
    evidence_run,
    judged,
    runner,
    say,
)

pytestmark = pytest.mark.fresh_database

HKO = "/weatherAPI/opendata/weather.php?dataType={}&lang=tc"


def _judge_calls(model: GeneratedModel) -> int:
    return sum(1 for body in model.requests if body["model"] == JUDGE)


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


async def test_each_case_is_rolled_up_from_a_message_that_entered_through_the_front_door(
    clean_pg_url, pg_template, tmp_path,
):
    """A delivered turn, a typed silence and a refused sender, each on its own restored subject."""
    model = GeneratedModel()
    cases = [
        case((say("ask"), Stimulus("settled", wait="turn_settled")), (
            check("ask", "outcome", **{"is": "delivered"}),
            check("settled", "outcome", **{"is": "delivered"}),
            check("ask", "tools", all=["send_reply"]),
            judged("ask", note="generated note"),
        ), name="delivered", requires=("send_reply", "participation")),
        case((say("chat", mention=False),), (
            check("chat", "outcome", **{"is": "silent:no_trigger"}), judged("chat"),
        ), name="silent"),
        case((say("ask", ADA),), (
            check("ask", "outcome", **{"is": "silent:sender_not_allowed"}),
        ), name="refused"),
    ]
    with evidence_run(tmp_path) as evidence:
        report, trials = await run_experiment(
            runner(clean_pg_url, pg_template, model, tmp_path), [(row, 1) for row in cases])
        events = read_events(evidence.path)

    assert [trial.verdict for trial in trials] == [PASS, PASS, PASS], trials
    assert report.scores == [1.0, 1.0, 1.0]
    assert [row["name"] for row in report.cases] == ["delivered@1/1", "silent@1/1", "refused@1/1"]
    assert [row["actual_output"] for row in report.cases] == [PASS, PASS, PASS]
    # A typed silence that passed its checks still reaches the judge; a refusal had no judge row.
    assert _judge_calls(model) == 2
    delivered_judgement = next(body for body in model.requests if body["model"] == JUDGE)
    sent = delivered_judgement["messages"][-1]["content"]
    assert "Generated criterion.\n\ngenerated note" in sent

    started = [row for row in events if row["kind"] == "stimulus.started"]
    admitted = [row for row in events if row["kind"] == "stimulus.admitted"]
    claims = [row for row in events if row["kind"] == "span_finished"
              and row["name"] == "queue.claim"
              and row["attributes"].get("nora.bridge.event_id") == "eval-0"]
    assert len(started) == 4 and len(admitted) == 3 and claims
    first, envelope = started[0], admitted[0]["envelope"]
    # The production envelope the journal holds: Miles' resolved account, stamped by the
    # semantic clock from the restore cut, never the wall clock or a generated sender.
    assert envelope["sender_id"] == "+852111" and envelope["sender_name"] == "Miles"
    assert envelope["event_id"] == "eval-0" and envelope["kind"] == "message"
    assert envelope["sent_ms"] == envelope["received_ms"] == envelope["queued_ms"]
    assert envelope["sent_ms"] == first["at_ms"] == first["input"]["sent_ms"]
    assert CUT_MS <= first["at_ms"] < CUT_MS + 60_000
    assert admitted[2]["envelope"]["sender_id"] == "+852222"
    assert trials[0].projections[1].outcome is not None
    assert [len(trial.projections) for trial in trials] == [len(row.stimuli) for row in cases]


async def test_a_failed_check_skips_the_judge_and_is_scoped_to_its_own_stimulus(
    clean_pg_url, pg_template, tmp_path,
):
    """`send_reply` ran for the first message only; the second stimulus did not call it."""
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case(
            (say("first"), say("second", mention=False)), (
                check("first", "tools", all=["send_reply"]),
                check("second", "tools", all=["send_reply"]),
                judged("second"),
            )))
    assert trial.verdict == FAIL, trial
    assert [result.verdict for result in trial.checks] == [PASS, FAIL]
    assert trial.judgments == () and _judge_calls(model) == 0


async def test_an_unavailable_world_response_is_unknown_end_to_end(
    clean_pg_url, pg_template, tmp_path,
):
    rows = [{"method": "GET", "path": HKO.format(kind), "unavailable": "no recorded reading"}
            for kind in ("rhrread", "flw")]
    world = World({"weather.url": "hko"}, {"hko": rows}, {"signal": "up"},
                  {"signal": "generated-self"})
    model = GeneratedModel(first_tool=("weather", {}))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path,
                             overrides={"weather.enabled": True}).run(case(
            (say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),
                            check("ask", "tools", all=["weather", "send_reply"])), world=world))
    assert [result.verdict for result in trial.checks] == [PASS, PASS], trial
    assert trial.verdict == UNKNOWN, trial
    assert any(item.text == "world.unavailable" for item in trial.projections[0].happened)


async def test_an_undeclared_world_call_is_an_error_end_to_end(
    clean_pg_url, pg_template, tmp_path,
):
    world = World({"weather.url": "hko"}, {"hko": []}, {"signal": "up"},
                  {"signal": "generated-self"})
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, GeneratedModel(first_tool=("weather", {})),
                             tmp_path, overrides={"weather.enabled": True}).run(case(
            (say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),), world=world))
    assert trial.verdict == ERROR
    assert trial.error is not None and "external_response_not_recorded" in trial.error


@pytest.mark.parametrize("requires", [("generated-unknown",), ("subagent",)])
async def test_an_unknown_or_unmet_requirement_is_an_error(
    clean_pg_url, pg_template, tmp_path, requires,
):
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path).run(case(
            (say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),), requires=requires))
    assert trial.verdict == ERROR
    assert trial.error == "EvidenceError: case requires an unknown or unavailable feature"


async def test_a_wait_that_never_settles_is_an_error(clean_pg_url, pg_template, tmp_path):
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path,
                             wait_seconds=1).run(case(
            (say("ask"), Stimulus("wake", wait="wake_closed")),
            (check("wake", "outcome", **{"is": "delivered"}),)))
    assert trial.verdict == ERROR
    assert trial.error is not None and trial.error.startswith("TimeoutError")


async def test_a_projection_over_the_evidence_budget_is_an_error(
    clean_pg_url, pg_template, tmp_path,
):
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path).run(case(
            (say("ask", text="x" * 300_000),), (check("ask", "outcome", **{"is": "delivered"}),)))
    assert trial.verdict == ERROR
    assert trial.error == "EvidenceError: projection exceeds the evidence budget"


async def test_preflight_requires_tools_admitted_by_the_engagement_surface(
    clean_pg_url, pg_template, tmp_path,
):
    turn = (say("ask"),)
    expected = (check("ask", "outcome", **{"is": "delivered"}),)
    run = runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path)
    with evidence_run(tmp_path):
        admitted = await run.run(case(turn, expected, requires=("intention_commit",)))
        omitted = await run.run(case(turn, expected, requires=("load_tools",)))
    assert admitted.verdict == PASS, admitted
    assert omitted.verdict == ERROR and "unavailable feature" in omitted.error


async def test_group_members_reads_the_restored_signal_roster(
    clean_pg_url, pg_template, tmp_path,
):
    import json
    from datetime import UTC, datetime

    from nora.infra.sql import create_sql_engine
    from nora.infra.sql.schema import MESSAGES, ROW_HISTORY
    from tests.integration.subject.eval_runner_support import ROOM

    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(MESSAGES.insert().values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group", ts=CUT_MS - 1,
                sender_id="+852222", person_id="ada", body="generated prior message",
                is_nora=0, sender_name="Ada",
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name == "messages",
            ).values(recorded_at=datetime.fromtimestamp((CUT_MS - 1) / 1000, UTC)))
    finally:
        await engine.dispose()
    model = GeneratedModel(first_tool=("group_members", {}))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case(
            (say("ask"),), (check("ask", "tools", all=["group_members", "send_reply"]),)))
    assert trial.verdict == PASS, trial
    results = [json.loads(msg["content"]) for body in model.requests for msg in body["messages"]
               if msg["role"] == "tool"]
    assert any(result.get("status") == "ok" and result.get("members") == ["Ada"]
               for result in results), results


@pytest.mark.parametrize("case_id,tool,arguments", [
    pytest.param("generated-giphy", "search_gifs", {"query": "generated wave"},
                 id="generated-giphy"),
])
async def test_each_declared_world_serves_its_case_and_is_required(
    case_id, tool, arguments, clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    from dataclasses import replace

    import yaml

    from evals.plan import CORPORA, discover_corpora
    from tests.integration.subject.eval_runner_support import declared_case

    monkeypatch.setenv("GIPHY_API_KEY", "generated-token")
    if case_id == "generated-giphy":
        row = declared_case(case_id)
        row["expect"].append({"at": "ask", "check": "tools", "all": [tool, "send_reply"]})
        row["world"].update(
            bindings={"tool_origins.giphy_url": "gif_api"},
            endpoints={"gif_api": [{
                "method": "GET", "path": "/v1/gifs/search"
                "?api_key=generated-token&q=generated+wave&limit=8&rating=pg",
                "response": {"status": 200, "json": {"data": [
                    {"id": "generated", "rating": "g", "title": "A wave"},
                ]}},
            }]},
        )
        (tmp_path / "generated.yaml").write_text(yaml.safe_dump({
            "schema_version": 1, "corpus": "generated",
            "defaults": {"k": 1, "bind": "pass@k"}, "cases": [row],
        }))
    corpora = discover_corpora(tmp_path if case_id == "generated-giphy" else CORPORA)
    [row] = [row for corpus in corpora for row in corpus.cases if row.id == case_id]
    without_http = World({}, {}, row.world.transports, row.world.handles)
    run = runner(clean_pg_url, pg_template, GeneratedModel(first_tool=(tool, arguments)), tmp_path)
    with evidence_run(tmp_path):
        served = await run.run(row)
        denied = await run.run(replace(row, world=without_http))
    assert served.verdict == PASS, served
    assert {hit["binding"] for hit in row.world.http.request_log} == set(row.world.bindings)
    assert row.world.http.request_log
    assert denied.verdict == ERROR
    assert denied.error is not None and "external_dependency_not_isolated" in denied.error


async def test_memory_search_reaches_the_declared_embedder(clean_pg_url, pg_template, tmp_path):
    from nora.infra.embedder import DIMENSIONS, fingerprint
    from nora.subject.embedder_dependency import EMBEDDER_PATH, EmbedderDependency

    model_id = "generated.gguf@123456789abc"
    world = World(
        {EMBEDDER_PATH: "embedder"}, {"embedder": [
            {"method": "GET", "path": "/props", "response": {
                "status": 200, "json": {"model_path": "/models/generated.gguf"},
            }},
            {"method": "POST", "path": "/embedding", "response": {
                "status": 200, "json": [{"embedding": [1.0] * DIMENSIONS}],
            }},
        ]}, {"signal": "up"}, {"signal": "generated-self"},
    )
    model = GeneratedModel(first_tool=("memory_search", {"query": "generated query"}))
    run = runner(clean_pg_url, pg_template, model, tmp_path, overrides={
        "memory.index.embed": True, "memory.index.embedder_model": model_id,
    })
    run.embedder = EmbedderDependency(fingerprint(model_id))
    with evidence_run(tmp_path):
        trial = await run.run(case(
            (say("ask"),), (check("ask", "tools", all=["memory_search", "send_reply"]),),
            world=world))
    assert trial.verdict == PASS, trial
    assert [(hit["method"], hit["path"]) for hit in world.http.request_log] == [
        ("GET", "/props"), ("POST", "/embedding"),
    ]
