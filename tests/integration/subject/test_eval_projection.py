"""Trace custody and the canonical SQL cut using generated trial evidence."""

from __future__ import annotations

import json
from contextlib import contextmanager
from tempfile import TemporaryFile

import pytest
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Status, StatusCode

from evals.checks import CheckResult, outcome, tools
from evals.judge import render_user_input
from evals.outcome import FAIL, PASS
from evals.projection import MAX_PROJECTION_BYTES, evidence_text, project
from evals.projection_schema import PARTS, EvidenceItem
from evals.rollup import roll_up
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.memo import SqlMemoStore
from nora.subject.effects import EffectScope, effect_boundary
from nora.subject.eval_evidence import EvidenceError, RunEvidence

NOW = 2_000_000_000_000
UNIT = "generated-unit"
ROOM = "generated-room"
WORLD = {"service": "generated-weather", "method": "GET", "path": "/generated",
         "reason": "historical_response_missing"}


@contextmanager
def _trace(tmp_path):
    provider = TracerProvider()
    tracer = provider.get_tracer(__name__)
    with TemporaryFile() as lock:
        evidence = RunEvidence(run_id="generated-projection", private_root=tmp_path / "private",
                               lock_fd=lock.fileno(), metadata={})
        with evidence.capture(provider), tracer.start_as_current_span("generated-container"):
            yield evidence, tracer


def _start(evidence, name):
    evidence.record("stimulus.started", stimulus_id=name, input={"text": name}, at_ms=NOW)


def _settle(evidence, name, state, **fields):
    evidence.record("stimulus.settled", stimulus_id=name, state=state, at_ms=NOW + 1,
                    receipt={"state": "done"}, **fields)


def _tool(tracer, name, *, arguments="{}"):
    with tracer.start_as_current_span(f"execute_tool {name}", attributes={
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.arguments": arguments,
        "gen_ai.tool.call.result": '[{"text":"generated result"}]',
    }) as span:
        return f"sp:{span.get_span_context().span_id:016x}"


async def _measure(evidence, cursor, span, engine, boundary, **items):
    return await project(evidence, cursor=cursor, root=span.get_span_context(), engine=engine,
                         boundary=boundary, effect_scope=EffectScope(UNIT, (("signal", ROOM),), ()),
                         **items)


async def _memo(engine, unit, title):
    return await SqlMemoStore(engine).create(
        unit=unit, platform="signal", conversation_id=ROOM, title=title,
        body="## Kept\n- Generated retained fact [1]", citations=("1",), mode="told",
        established_by="generated-cognition", model=None, now_ms=NOW,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", [PASS, FAIL])
@pytest.mark.parametrize(("operation", "tool", "event", "details", "span_error"), [
    pytest.param("execute_tool", "message_send", "tool_started", {"cancelled": "guard veto"},
                 True, id="tool-veto"),
    pytest.param("execute_tool", "generated_read", "tool_finished",
                 {"error_type": "ValidationError",
                  "argument_validation": "rejected_before_dispatch"},
                 True, id="tool-error"),
    pytest.param("chat", None, "call_finished", {"error_type": "TimeoutError", "retry": True},
                 False, id="retry-event"),
    pytest.param("chat", None, "call_finished", {"error_type": "TimeoutError", "retry": True},
                 True, id="retry-span"),
    pytest.param(None, None, "tool_finished",
                 {"error_type": "ValidationError",
                  "argument_validation": "rejected_before_dispatch"},
                 False, id="orphan-validation"),
])
async def test_behavioural_evidence_preserves_trial_verdict(
    tmp_path, clean_pg_url, verdict, operation, tool, event, details, span_error,
):
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "first")
                with tracer.start_as_current_span("generated-attempt") as attempt:
                    if operation:
                        attempt.set_attribute("gen_ai.operation.name", operation)
                    if tool:
                        attempt.set_attribute("gen_ai.tool.name", tool)
                    attempt.add_event(event, details)
                    if span_error:
                        attempt.set_status(Status(StatusCode.ERROR))
                with tracer.start_as_current_span("chat", attributes={
                    "gen_ai.operation.name": "chat",
                }) as retry:
                    retry.add_event("call_finished", {"retry": False})
                _settle(evidence, "first", "delivered", text="generated final")
            measured = await _measure(evidence, cursor, root, engine, boundary)
    finally:
        await engine.dispose()

    assert roll_up(measured, [CheckResult(verdict, "generated")], []) == verdict
    citation = f"sp:{attempt.get_span_context().span_id:016x}"
    item = next(item for item in measured.did if item.citation == citation)
    payload = json.loads(evidence_text(item, measured))
    assert payload["events"][0]["attributes"] == details
    assert dict(item.fields).get("status") == ("error" if tool else None)


@pytest.mark.asyncio
async def test_explicit_null_settlement_text_projects_as_empty(tmp_path, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "first")
                _settle(evidence, "first", "silent", reason="generated_suppressed", text=None)
            measured = await _measure(evidence, cursor, root, engine, boundary)
    finally:
        await engine.dispose()

    assert measured.outcome is not None and measured.final is not None
    assert (json.loads(evidence_text(measured.outcome, measured))["text"], measured.final.text) == (
        "", "",
    )


@pytest.mark.asyncio
async def test_trial_parts_trace_and_citations_are_bound_to_their_sources(tmp_path, clean_pg_url):
    scope = EvidenceItem("ref:scope", "generated scope")
    fact = EvidenceItem("db:fact", "generated oracle fact")
    engine = create_sql_engine(clean_pg_url)
    try:
        await _memo(engine, UNIT, "generated prior memo")
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            sibling = _tool(tracer, "generated_sibling")
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "first")
                body = '{"messages":[{"role":"user","content":"generated shown"}]}'
                with tracer.start_as_current_span("chat", attributes={
                    "gen_ai.operation.name": "chat",
                }) as model:
                    model.add_event("nora.model.request", {"nora.model.request.body": body})
                    read = _tool(tracer, "generated_read", arguments='{"query":"generated input"}')
                sent = _tool(tracer, "message_send")
                _settle(evidence, "first", "delivered", text="generated delivered text")
                _start(evidence, "last")
                with tracer.start_as_current_span("generated-boundary", context=Context()):
                    evidence.record("world.unavailable", **WORLD)
                _settle(evidence, "last", "silent", reason="generated_suppressed")
                with tracer.start_as_current_span("chat", attributes={
                    "gen_ai.operation.name": "chat", "nora.model.role": "judge",
                }) as judge:
                    judge.add_event("nora.model.request", {"nora.model.request.body": "judge text"})
                    judge_child = _tool(tracer, "generated_judge_child")
                own = await _memo(engine, UNIT, "generated owned memo")
                foreign = await _memo(engine, "another-generated-unit", "generated foreign memo")
            measured = await _measure(
                evidence, cursor, root, engine, boundary, scope=(scope,), facts=(fact,))
            original = evidence.since(cursor)
    finally:
        await engine.dispose()

    assert all(getattr(measured, part) for part in PARTS)
    assert measured.scope == (scope,)
    assert measured.facts == (fact,)
    assert measured.stimulus is not None
    assert json.loads(measured.stimulus.text) == {"text": "last"}
    assert json.loads(measured.earlier[0].text) == {"text": "first"}
    assert measured.shown[0].text == body
    model_id = f"sp:{model.get_span_context().span_id:016x}"
    assert [item.citation for item in measured.did] == [model_id, read, sent]
    assert "generated result" in measured.did[1].text
    assert tools(measured, {"args_include": {"generated_read": ["generated input"]}},
                 semantic_now_ms=NOW).verdict == PASS
    silence = outcome(measured, {"is": "silent:generated_suppressed"}, semantic_now_ms=NOW)
    assert silence.verdict == PASS
    assert measured.final.text == ""
    assert measured.final.citation.endswith(":final")
    assert render_user_input("generated expectation", measured).citation_ids == measured.emitted_ids
    assert sibling not in measured.emitted_ids and judge_child not in measured.emitted_ids
    assert f"sp:{judge.get_span_context().span_id:016x}" not in measured.emitted_ids
    deliveries = [
        item for item in measured.happened if dict(item.fields).get("state") == "delivered"
    ]
    assert len(deliveries) == 1
    assert json.loads(deliveries[0].text)["text"] == "generated delivered text"
    boundary_items = [item for item in measured.happened if item.text == "world.unavailable"]
    assert len(boundary_items) == 1
    assert boundary_items[0].citation.startswith("bnd:")
    assert dict(boundary_items[0].fields) == WORLD
    assert str(own.id) in str(measured.happened)
    assert str(foreign.id) not in str(measured.happened)
    assert "generated prior memo" not in str(measured.happened)
    sources = [measured.resolve(citation) for citation in measured.emitted_ids]
    assert all(source in original or source in (scope, fact)
               or (source["source"] in {"memo", "memo_revision"}
                   and str(own.id) in str(source)) for source in sources)
    with pytest.raises(KeyError):
        measured.resolve("sp:0000000000000001")


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unsettled", "errored", "missing", "silent"])
async def test_invalid_settlement_is_an_evidence_error(tmp_path, clean_pg_url, state):
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "message")
                if state != "missing":
                    _settle(evidence, "message", state)
            with pytest.raises(EvidenceError, match={
                "errored": "stimulus errored", "silent": "settled silence has no reason",
                "unsettled": "stimulus unsettled", "missing": "stimulus unsettled",
            }[state]):
                await _measure(evidence, cursor, root, engine, boundary)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_300_kb_projection_is_factored_and_every_value_is_recoverable(
    tmp_path, clean_pg_url,
):
    # Non-ASCII content ensures the budget is in UTF-8 bytes.
    repeated = "木" * 50_000
    first = EvidenceItem("db:first", repeated)
    second = EvidenceItem("db:second", repeated)
    assert len((first.text + second.text).encode()) == 300_000
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "message")
                _settle(evidence, "message", "delivered", text="generated delivery")
            measured = await _measure(evidence, cursor, root, engine, boundary,
                                      facts=(first, second))
    finally:
        await engine.dispose()

    retained, = [item for item in measured.earlier if item.citation.startswith("ref:")]
    rendered = render_user_input("generated expectation", measured)
    assert len(rendered.message.encode()) < MAX_PROJECTION_BYTES
    assert measured.resolve(retained.citation) in (first, second)
    assert tuple(evidence_text(item, measured) for item in measured.facts) == (repeated, repeated)
    assert all(measured.resolve(item.citation) == source
               for item, source in zip(measured.facts, (first, second), strict=True))
    assert measured.final.text == "generated delivery"


@pytest.mark.asyncio
async def test_unique_over_budget_evidence_is_rejected(tmp_path, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "message")
                _settle(evidence, "message", "delivered", text="木" * 100_000)
            with pytest.raises(EvidenceError, match="projection exceeds the evidence budget"):
                await _measure(evidence, cursor, root, engine, boundary)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_repeated_arguments_factor_inside_distinct_call_records(tmp_path, clean_pg_url):
    phrase = "木" * 50_000 + ' a quoted "generated" value'
    arguments = json.dumps({"query": phrase}, ensure_ascii=False)
    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        with _trace(tmp_path) as (evidence, tracer):
            cursor = evidence.cursor()
            with tracer.start_as_current_span("generated-trial") as root:
                _start(evidence, "message")
                _tool(tracer, "generated_read", arguments=arguments)
                _tool(tracer, "generated_second_read", arguments=arguments)
                _settle(evidence, "message", "declined_at_admission")
            measured = await _measure(evidence, cursor, root, engine, boundary)
    finally:
        await engine.dispose()

    assert len(measured.did) == 2
    for item in measured.did:
        assert item.text != evidence_text(item, measured)
        span = json.loads(evidence_text(item, measured))
        assert span["attributes"]["gen_ai.tool.call.arguments"] == arguments
    criterion = {"args_last": {"generated_read": {"query": phrase}}}
    assert tools(measured, criterion, semantic_now_ms=NOW).verdict == PASS
    assert outcome(measured, {"is": "declined_at_admission"}, semantic_now_ms=NOW).verdict == PASS
