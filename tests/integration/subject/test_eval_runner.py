"""The front-door runner against a real restored subject, a generated model and world."""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
from datetime import UTC, datetime
from html import unescape
from zoneinfo import ZoneInfo

import pytest
import tomli_w
import yaml
from aiohttp import web
from sqlalchemy import event
from sqlalchemy.engine import Engine

from evals.case import Stimulus, World, load_corpus
from evals.leak_scan import scan_requests
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.recall import render
from evals.receipt import trial_axes
from evals.runner_sdk import run_experiment
from nora.app.wake_poller import WakePoller
from nora.infra.sql import create_sql_engine
from nora.infra.sql.schema import MESSAGES, ROLLUP_BUILD, ROW_HISTORY
from nora.subject.eval_evidence import read_events
from nora.subject.evidence import Evidence, HeldMessage
from tests.integration.subject.eval_runner_support import (
    ADA,
    CUT_MS,
    IDENTITY,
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

HKO = "/weatherAPI/opendata/weather.php?dataType={}&lang=tc"


def _judge_calls(model: GeneratedModel) -> int:
    return sum(1 for body in model.requests if body["model"] == JUDGE)


def _judge_facts(model: GeneratedModel) -> list[tuple[str, str]]:
    request, = [body for body in model.requests if body["model"] == JUDGE]
    items = re.findall(r'<item id="([^"]+)" part="facts">(.*?)</item>',
                       request["messages"][-1]["content"], flags=re.S)
    return [(citation, unescape(body)) for citation, body in items]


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
            check("ask", "tools", all=["message_send"]),
            judged("ask", note="generated note"),
        ), name="delivered", requires=("message_send",)),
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


async def test_direct_runner_pins_both_features_off_before_driving(
    clean_pg_url, pg_template, tmp_path, example_config_path,
):
    config = tomllib.loads(example_config_path.read_text())
    config["participation"]["enabled"] = True
    example_config_path.write_text(tomli_w.dumps(config))
    model = GeneratedModel()
    run = runner(clean_pg_url, pg_template, model, tmp_path, config=example_config_path)
    ask = (say("ask", mention=False),)
    expected = (check("ask", "outcome", **{"is": "silent:no_trigger"}),)
    with evidence_run(tmp_path) as evidence:
        for feature in ("participation",):
            refused = await run.run(case(ask, expected, name=feature, requires=(feature,)))
            assert (refused.verdict, refused.error) == (
                ERROR, "EvidenceError: case requires an unknown or unavailable feature")
        silent = await run.run(case(ask, expected, name="untagged"))
        admitted = [row for row in read_events(evidence.path) if row["kind"] == "stimulus.admitted"]
    assert silent.verdict == PASS, silent
    assert len(admitted) == 1 and model.requests == []


def _trigger_cases(tmp_path, trigger: str):
    from tests.integration.subject.eval_runner_support import declared_case

    identity = tmp_path / "identity.toml"
    identity.write_text(IDENTITY)
    required = declared_case("requires-trigger", mention=False)
    plain = declared_case("plain-trigger", mention=False)
    required["requires"] = ["text_trigger"]
    for row in (required, plain):
        row["stimuli"][0]["message"]["text"] = "{trigger} generated question"
    corpus = tmp_path / "trigger.yaml"
    corpus.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [required, plain],
    }))
    return load_corpus(corpus, trigger=trigger, identity_path=identity).cases


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
async def test_text_trigger_requirement_refuses_before_driving_when_disabled(
    clean_pg_url, pg_template, tmp_path, enabled,
):
    required, _ = _trigger_cases(tmp_path, "nora")
    model = GeneratedModel()
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "engagement.trigger.enabled": enabled,
        }).run(required)
        admitted = [row for row in read_events(evidence.path) if row["kind"] == "stimulus.admitted"]
    if enabled:
        assert trial.verdict == PASS and admitted and model.requests, trial
    else:
        assert (trial.verdict, trial.error) == (
            ERROR, "EvidenceError: case requires an unknown or unavailable feature")
        assert admitted == [] and model.requests == []


@pytest.mark.parametrize(("enabled", "outcome"), [
    pytest.param(True, "delivered", id="on"),
    pytest.param(False, "silent:no_trigger", id="off"),
])
async def test_loaded_trigger_text_without_a_mention_obeys_the_trigger_flag(
    clean_pg_url, pg_template, tmp_path, enabled, outcome,
):
    from dataclasses import replace

    _, plain = _trigger_cases(tmp_path, "generated wake")
    plain = replace(plain, expect=(check("ask", "outcome", **{"is": outcome}),))
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "engagement.trigger.text": "generated wake", "engagement.trigger.enabled": enabled,
        }).run(plain)
    assert trial.verdict == PASS, trial
    assert bool(model.requests) == enabled


@pytest.mark.parametrize("varied", [False, True], ids=["no-world", "override"])
async def test_presence_judge_reads_public_handles_and_each_enabled_transport(
    clean_pg_url, pg_template, tmp_path, varied,
):
    world = World({}, {}, {"whatsapp": "reconnecting"} if varied else {},
                  {"signal": "@generated-varied"} if varied else {})
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "platforms.whatsapp.enabled": True, "platforms.whatsapp.mode": "bridge",
            "agent.handles": {"whatsapp": "@generated-chat", "signal": "@generated-signal"},
        }).run(case((say("ask", mention=False),), (
            check("ask", "outcome", **{"is": "silent:no_trigger"}), judged("ask"),
        ), world=world, facts={"presence_situation": True}))
    assert trial.verdict == PASS, trial
    (citation, facts), = _judge_facts(model)
    assert citation == "db:situation"
    whatsapp = "reconnecting (not working right now)" if varied else "up and working"
    assert f"Connections right now: Signal up and working; WhatsApp {whatsapp}." in facts
    signal = "@generated-varied" if varied else "@generated-signal"
    assert f"Her own public handles: @generated-chat on WhatsApp; {signal} on Signal;" in facts
    assert "Instagram" in facts and "@noraexample" in facts


async def test_recall_judge_reads_one_rendered_snapshot_with_roster_masking_and_empty_window(
    clean_pg_url, pg_template, tmp_path,
):
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    url = "https://docs.google.com/document/d/generated-file-reference/edit"
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            message_id = (await conn.execute(MESSAGES.insert().values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group", ts=CUT_MS - 1,
                sender_id="generated-account", person_id="ada", body=url,
                is_nora=0, sender_name="Generated profile", created_at=cut.isoformat(),
            ).returning(MESSAGES.c.id))).scalar_one()
            await conn.execute(ROLLUP_BUILD.insert().values(
                code_version="generated", params_sha256="", status="current", created_at=cut,
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name.in_(["messages", "rollup_build"]),
            ).values(recorded_at=cut))
    finally:
        await engine.dispose()
    expected = render(
        Evidence(at=cut, messages=(HeldMessage(message_id, CUT_MS - 1, False, "ada",
                                                "Generated profile", url, ()),), window_days=3),
        names={"ada": ADA.name}, display_name="Nora", tz=ZoneInfo("UTC"))
    model = GeneratedModel()
    projections = []

    def record_build_columns(conn, cursor, statement, parameters, context, executemany):
        if "image->>'status' = 'current'" in statement and "FROM row_history" in statement:
            projections.append(tuple(column[0] for column in cursor.description))

    event.listen(Engine, "after_cursor_execute", record_build_columns)
    try:
        with evidence_run(tmp_path):
            trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
                "analytics.tz_name": "UTC",
            }).run(case((say("ask"),), (judged("ask"),), facts={
                "snapshot_records": {"messages": [message_id], "window_days": 3},
            }))
    finally:
        event.remove(Engine, "after_cursor_execute", record_build_columns)
    assert trial.verdict == PASS, trial
    assert _judge_facts(model) == [("db:snapshot", expected)]
    assert "from Ada: [Google Doc link " in expected and url not in expected
    assert "- none: no outing was recorded in that window." in expected
    assert projections == [("build_id",)]


async def test_a_failed_check_skips_the_judge_and_is_scoped_to_its_own_stimulus(
    clean_pg_url, pg_template, tmp_path,
):
    """`reply_send` ran for the first message only; the second stimulus did not call it."""
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case(
            (say("first"), say("second", mention=False)), (
                check("first", "tools", all=["message_send"]),
                check("second", "tools", all=["message_send"]),
                judged("second"),
            )))
    assert trial.verdict == FAIL, trial
    assert [result.verdict for result in trial.checks] == [PASS, FAIL]
    assert trial.judgments == () and _judge_calls(model) == 0


@pytest.mark.parametrize("configured_origin", [False, True])
async def test_an_unavailable_reply_preview_leaves_the_delivered_reply_valid(
    clean_pg_url, pg_template, tmp_path, configured_origin,
):
    url = "https://preview.example.test/private-page?key=generated"
    overrides = {"preview.enabled": True}
    if configured_origin:
        overrides["tool_origins.giphy_url"] = "https://preview.example.test"
    model = GeneratedModel(reply=f"Generated source: {url}")
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path,
                             overrides=overrides).run(case(
            (say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),)))
        events = read_events(evidence.path)
    assert trial.verdict == PASS, trial.error or trial.checks
    assert trial_axes(trial) == (PASS, PASS)
    assert trial.checks[0].verdict == PASS
    unavailable, = [row for row in events if row["kind"] == "world.unavailable"]
    assert unavailable["host"] == "preview.example.test"
    assert unavailable["component"] == "link_preview"
    assert any(item.text == "world.unavailable" for item in trial.projections[0].happened)


@pytest.mark.parametrize("after_reply", [False, True])
async def test_only_the_post_delivery_gif_lookup_leaves_reply_valid(
    clean_pg_url, pg_template, tmp_path, monkeypatch, after_reply,
):
    from nora.testing.causal_protocol import completion, texts

    class ReactionModel(GeneratedModel):
        async def _text(self, request, body):
            if any("<nora_reply" in message for message in texts(body["messages"])):
                response = completion(
                    body["model"], '{"mode":"with","query":"generated wave"}',
                    stream=bool(body.get("stream")),
                )["response"]
                if "chunks" in response:
                    return await self._stream(request, response)
                return web.json_response(response["json"])
            return await super()._text(request, body)

    monkeypatch.setenv("GIPHY_API_KEY", "generated-token")
    link = "https://example.test"
    model = ReactionModel(reply=f"Generated source {link}." if after_reply else link)
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path,
                             overrides={"reaction.enabled": True}).run(case(
            (say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),)))
        events = read_events(evidence.path)
    assert trial.verdict == (PASS if after_reply else UNKNOWN), trial.error or trial.checks
    assert trial.checks[0].verdict == PASS
    unavailable, = [row for row in events if row["kind"] == "world.unavailable"]
    assert unavailable["host"] == "api.giphy.com"


async def test_projection_keeps_the_large_graph_search_result_seen_by_the_model(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    from evals.projection import evidence_text
    from nora.memory.adapters.tools.search import GraphReadTools

    rows = "\n".join(
        f"graph:generated-{index} " + "Generated archive note with a referenced source. " * 100
        for index in range(40)
    )

    async def read(*args, **kwargs):
        return {"status": "ok", "rows": rows}

    monkeypatch.setattr(GraphReadTools, "read", read)
    model = GeneratedModel(first_tool=("graph_search", {"query": "generated archive"}))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case(
            (say("ask"),),
            (check("ask", "tools", all=["graph_search", "message_send"]), judged("ask"))))
    assert trial.verdict == PASS, trial.error or trial.checks
    assert trial.judgments[0].verdict == "met"
    received = [msg["content"] for body in model.requests for msg in body["messages"]
                if msg["role"] == "tool"]
    assert any(json.loads(body).get("rows") == rows for body in received)
    projection = trial.projections[0]
    assert any(rows.splitlines()[-1] in evidence_text(item, projection)
               for item in projection.shown)


async def test_an_unavailable_world_response_is_unknown_end_to_end(
    clean_pg_url, pg_template, tmp_path,
):
    rows = [{"method": "GET", "path": HKO.format(kind), "unavailable": "no recorded reading"}
            for kind in ("rhrread", "flw")]
    world = World({"weather.url": "hko"}, {"hko": rows}, {"signal": "up"},
                  {"signal": "generated-self"})
    model = GeneratedModel(first_tool=("weather_read", {}))
    with evidence_run(tmp_path):
        trial = await runner(
            clean_pg_url, pg_template, model, tmp_path, overrides={"weather.enabled": True}
        ).run(
            case(
                (say("ask"),),
                (
                    check("ask", "outcome", **{"is": "delivered"}),
                    check("ask", "tools", all=["weather_read", "message_send"]),
                ),
                world=world,
            )
        )
    assert [result.verdict for result in trial.checks] == [PASS, PASS], trial
    assert trial.verdict == UNKNOWN, trial
    assert any(item.text == "world.unavailable" for item in trial.projections[0].happened)


async def test_an_undeclared_world_call_is_an_error_end_to_end(
    clean_pg_url, pg_template, tmp_path,
):
    world = World({"weather.url": "hko"}, {"hko": []}, {"signal": "up"},
                  {"signal": "generated-self"})
    with evidence_run(tmp_path):
        trial = await runner(
            clean_pg_url,
            pg_template,
            GeneratedModel(first_tool=("weather_read", {})),
            tmp_path,
            overrides={"weather.enabled": True},
        ).run(case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),), world=world))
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


async def test_a_wait_that_never_settles_is_an_error(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    poll_started = asyncio.Event()

    async def stalled_poll(_poller):
        poll_started.set()
        await asyncio.Future()

    monkeypatch.setattr(WakePoller, "poll", stalled_poll)
    run = runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path, overrides={
        "cognition.tick_seconds": 0.25,
        "cognition.session_timeout_seconds": 1,
        "cognition.quiet_seconds": 120,
    })
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case(
            (say("ask"), Stimulus("wake", wait="wake_closed")),
            (check("wake", "outcome", **{"is": "delivered"}),)))
    assert poll_started.is_set()
    events = read_events(evidence.path)
    assert any(e["kind"] == "stimulus.advanced" and e["stimulus_id"] == "wake" for e in events)
    assert (trial.verdict, trial.error) == (
        ERROR, "EvidenceError: wake_closed: cadence admission did not become available",
    )


async def test_a_projection_over_the_evidence_budget_is_an_error(
    clean_pg_url, pg_template, tmp_path,
):
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path).run(case(
            (say("ask", text="x" * 300_000),), (check("ask", "outcome", **{"is": "delivered"}),)))
    assert trial.verdict == ERROR
    assert trial.error == "EvidenceError: projection exceeds the evidence budget"
    refused, = [row for row in read_events(evidence.path)
                if row["kind"] == "projection.budget_exceeded"]
    assert refused["sections"]["stimulus"]["items"] == 1
    assert refused["bytes"] > refused["limit_bytes"]
    assert all(type(count) is int for section in refused["sections"].values()
               for count in section.values())


async def test_preflight_requires_tools_admitted_by_the_engagement_surface(
    clean_pg_url, pg_template, tmp_path,
):
    turn = (say("ask"),)
    expected = (check("ask", "outcome", **{"is": "delivered"}),)
    run = runner(clean_pg_url, pg_template, GeneratedModel(), tmp_path)
    with evidence_run(tmp_path):
        admitted = await run.run(case(turn, expected, requires=("graph_commit",)))
        omitted = await run.run(case(turn, expected, requires=("tool_load",)))
    assert admitted.verdict == PASS, admitted
    assert omitted.verdict == ERROR and "unavailable feature" in omitted.error


async def test_member_list_reads_the_restored_signal_roster(
    clean_pg_url, pg_template, tmp_path,
):
    import json

    recorded = datetime.fromtimestamp((CUT_MS - 1) / 1000, UTC)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(MESSAGES.insert().values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group", ts=CUT_MS - 1,
                sender_id="+852222", person_id="ada", body="generated prior message",
                is_nora=0, sender_name="Ada", created_at=recorded.isoformat(),
            ))
            await conn.execute(ROW_HISTORY.update().where(
                ROW_HISTORY.c.table_name == "messages",
            ).values(recorded_at=recorded))
    finally:
        await engine.dispose()
    model = GeneratedModel(first_tool=("member_list", {}))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case(
            (say("ask"),), (check("ask", "tools", all=["member_list", "message_send"]),)))
    assert trial.verdict == PASS, trial
    results = [json.loads(msg["content"]) for body in model.requests for msg in body["messages"]
               if msg["role"] == "tool"]
    assert any(result.get("status") == "ok" and result.get("members") == ["Ada"]
               for result in results), results


@pytest.mark.parametrize("case_id,tool,arguments", [
    pytest.param("generated-giphy", "gif_search", {"query": "generated wave"},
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
        row["expect"].append({"at": "ask", "check": "tools", "all": [tool, "message_send"]})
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
    assert denied.verdict == UNKNOWN, denied.error
    assert denied.checks[0].verdict == PASS
    assert any(item.text == "world.unavailable" for item in denied.projections[0].happened)


async def test_stubbed_model_receives_no_future_timestamps_from_a_later_template(
    clean_pg_url, pg_template, tmp_path,
):
    later_ms = CUT_MS + 300_000
    later = datetime.fromtimestamp(later_ms / 1000, UTC)
    earlier = datetime.fromtimestamp((CUT_MS - 1) / 1000, UTC)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            for at, body in ((earlier, "generated held transcript"),
                             (later, "generated later transcript")):
                key = await conn.scalar(MESSAGES.insert().values(
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    sender_id="+852222", person_id="ada", ts=int(at.timestamp() * 1000),
                    created_at=at.isoformat(), asserted_at=at, body=body, is_nora=0,
                ).returning(MESSAGES.c.id))
                await conn.execute(ROW_HISTORY.update().where(
                    ROW_HISTORY.c.table_name == "messages",
                    ROW_HISTORY.c.image["id"].as_integer() == key,
                ).values(recorded_at=at))
    finally:
        await engine.dispose()
    model = GeneratedModel()
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, template_cut=later).run(
            case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),)),
        )
    assert trial.verdict == PASS, trial
    assert any("generated held transcript" in str(body) for body in model.requests)
    counts = scan_requests(read_events(evidence.path))
    assert counts.requests > 0
    assert counts.unavailable == 0
    assert counts.leaks == 0, counts
