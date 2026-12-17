"""Deterministic expectations and the behaviour roll-up."""

import itertools
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from evals.checks import CheckResult, outcome, tools
from evals.graph_observation import intentions
from evals.judge import JudgeResult
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.projection_schema import EvidenceItem, Projection
from evals.rollup import roll_up

NOW = int(datetime(2026, 9, 28, 12, tzinfo=UTC).timestamp() * 1000)


def _span(tool, index, arguments):
    typed = (("type", "tool"), ("tool", tool))
    attrs = {} if arguments is None else {"gen_ai.tool.call.arguments": json.dumps(arguments)}
    return EvidenceItem(f"sp:{index}", json.dumps({"attributes": attrs, "events": []}), typed)


@pytest.fixture
def projection():
    return Projection(
        scope=(), stimulus=None,
        shown=(EvidenceItem("sp:time", "Right now it is Wednesday 23 September 2026, 14:00."),),
        facts=(),
        did=(
            _span("tool_load", 1, {"tools": ["read_item", "message_send"]}),
            _span("read_item", 2, {"query": "Tuesday, 29 September 2026"}),
            _span("message_send", 3, {"text": "generated first", "more": True}),
            _span("message_send", 4, {"text": "generated final"}),
        ),
        happened=(), outcome=None, final=EvidenceItem("bnd:final", "generated final"), earlier=(),
    )


@pytest.mark.parametrize(("fields", "expected", "different"), [
    ((("type", "delivery"), ("state", "delivered")), "delivered", "declined_at_admission"),
    ((("type", "silence"), ("reason", "suppressed")), "silent:suppressed", "silent:other"),
    ((("type", "admission"), ("state", "declined_at_admission")), "declined_at_admission",
     "delivered"),
])
def test_outcome_matches_observed_state_and_exact_silence_reason(
    projection, fields, expected, different,
):
    measured = replace(projection, outcome=EvidenceItem("bnd:outcome", "", fields))
    assert outcome(measured, {"is": expected}, semantic_now_ms=NOW).verdict == PASS
    assert outcome(measured, {"is": different}, semantic_now_ms=NOW).verdict == FAIL
    assert outcome(projection, {"is": expected}, semantic_now_ms=NOW).verdict == ERROR


@pytest.mark.parametrize(("criterion", "passing", "failing"), [
    ("any", ["unknown", "message_send"], ["tool_load"]),
    ("all", ["read_item", "message_send"], ["read_item", "missing"]),
    ("forbid", ["tool_load", "missing"], ["read_item"]),
    ("before", {"read_item": ["message_send"]}, {"message_send": ["read_item"]}),
    ("args_include", {"message_send": ["GENERATED", "final"]},
     {"message_send": ["first", "final"]}),
    ("args_exclude", {"message_send": ["missing"]}, {"message_send": ["first"]}),
    ("args_last", {"message_send": {"more": False}}, {"message_send": {"more": True}}),
    ("args_date", {"read_item": "tuesday"}, {"read_item": "wednesday"}),
])
def test_each_tools_criterion_distinguishes_pass_from_fail(projection, criterion, passing, failing):
    assert tools(projection, {criterion: passing}, semantic_now_ms=NOW).verdict == PASS
    assert tools(projection, {criterion: failing}, semantic_now_ms=NOW).verdict == FAIL


@pytest.mark.parametrize("encoding", ["arguments", "tool-message"])
def test_ascii_escaped_arguments_match_unicode_patterns(projection, encoding):
    raw = json.dumps({"query": "香港"})
    span = {
        "attributes": {"gen_ai.tool.call.arguments": raw} if encoding == "arguments" else {},
        "events": [{"name": "gen_ai.tool.message", "attributes": {"content": raw}}]
        if encoding == "tool-message" else [],
    }
    measured = replace(projection, did=(replace(projection.did[1], text=json.dumps(span)),))
    assert tools(measured, {"args_include": {"read_item": ["香港"]}},
                 semantic_now_ms=NOW).verdict == PASS


def test_args_date_moves_with_semantic_time_and_ignores_the_shown_clock(projection):
    spec = {"args_date": {"read_item": "tuesday"}}
    assert tools(projection, spec, semantic_now_ms=NOW).verdict == PASS
    assert tools(projection, spec, semantic_now_ms=NOW - 7 * 86_400_000).verdict == FAIL


def test_tool_results_cannot_satisfy_an_argument_criterion(projection):
    read = {
        "attributes": {"gen_ai.tool.call.arguments": "{}"},
        "events": [{"name": "gen_ai.choice", "attributes": {"message": "secret"}}],
    }
    span = replace(projection.did[1], text=json.dumps(read))
    measured = replace(projection, did=(span,))
    assert tools(measured, {"args_include": {"read_item": ["secret"]}},
                 semantic_now_ms=NOW).verdict == FAIL
    assert tools(measured, {"args_exclude": {"read_item": ["secret"]}},
                 semantic_now_ms=NOW).verdict == PASS


def test_a_missing_input_cannot_clear_an_exclusion(projection):
    calls = (*projection.did, _span("message_send", 5, None))
    assert tools(replace(projection, did=calls), {"args_exclude": {"message_send": ["unknown"]}},
                 semantic_now_ms=NOW).verdict == ERROR


def test_roll_up_truth_table(projection):
    unavailable = EvidenceItem("bnd:world", "world.unavailable", (
        ("service", "generated"), ("method", "GET"), ("path", "/a"), ("reason", "unknown")))
    # Each column is an independent signal, so the matrix includes simultaneous signals.
    partition = (
        (ERROR, lambda error, world, failed, not_met, cannot_tell: error),
        (UNKNOWN, lambda error, world, failed, not_met, cannot_tell: world),
        (FAIL, lambda error, world, failed, not_met, cannot_tell: failed or not_met),
        (UNKNOWN, lambda error, world, failed, not_met, cannot_tell: cannot_tell),
        (PASS, lambda *args: True),
    )
    for signals in itertools.product((False, True), repeat=5):
        error, world, failed, not_met, cannot_tell = signals
        measured = replace(projection, happened=(unavailable,) if world else ())
        checks = [CheckResult(FAIL if failed else PASS, "generated")]
        judged = [JudgeResult("not_met" if not_met else "met"),
                  JudgeResult("cannot_tell" if cannot_tell else "met")]
        expected = next(verdict for verdict, predicate in partition if predicate(*signals))
        assert roll_up(measured, checks, judged, call_error=error) == expected, signals


@pytest.mark.parametrize("error_from", ["projection", "check", "judge", "span", "lifecycle"])
def test_every_error_source_beats_unavailable_and_failure(projection, error_from):
    unavailable = EvidenceItem("bnd:world", "world.unavailable")
    measured = replace(projection, happened=(unavailable,))
    checks = [CheckResult(FAIL, "generated")]
    judged = [JudgeResult("not_met")]
    if error_from == "check":
        checks.append(CheckResult(ERROR, "generated"))
    elif error_from == "judge":
        judged.append(JudgeResult.failure("generated"))
    elif error_from in {"span", "lifecycle"}:
        span_type = "model" if error_from == "span" else "call_lifecycle"
        failed = EvidenceItem("sp:failed", "", (("type", span_type), ("status", "error")))
        measured = replace(measured, did=(failed,))
    elif error_from == "projection":
        measured = None
    assert roll_up(measured, checks, judged) == ERROR


def test_multiview_graph_result_fits_without_losing_the_original_evidence(projection):
    from evals.judge import render_user_input
    from evals.projection import _span_items, evidence_text, fit_projection, projection_budget
    from nora.domain.prompt import escape

    def span(index, attributes, event, payload):
        return {
            "span_id": str(index), "name": attributes.get("gen_ai.tool.name", "chat"),
            "attributes": attributes, "start_time": index, "end_time": index + 1,
            "status": "StatusCode.OK",
            "events": [{"name": event, "timestamp": index, "attributes": payload}],
        }

    def model(index, messages):
        return span(index, {"gen_ai.operation.name": "chat"}, "nora.model.request", {
            "nora.model.request.body": json.dumps({"messages": messages}, ensure_ascii=False),
        })

    results = [json.dumps({
        "status": "partial", "note": "The graph read reached a limit.",
        "rows": "\n".join(
            f'graph:generated-{call}-{row} <item type="chat">'
            + '「睇過呢個展覽」 & "generated review" \\ archive ' * 24 + "</item>"
            for row in range(12)
        ),
        "keys": [["item", f"generated-{call}-{row}"] for row in range(12)],
    }, ensure_ascii=False) for call in range(4)]
    messages = [
        {"role": "system", "content": "Generated instruction for the room. " * 1150},
        {"role": "user", "content": '「上次我哋講過邊個展覽？」\n' * 1350},
    ]
    tool_messages = [{"role": "tool", "content": result} for result in results]
    subjects = [model(index, messages + tool_messages[:index]) for index in range(5)]
    tool_spans = [span(index + 5, {"gen_ai.tool.name": "graph_search"}, "gen_ai.choice", {
        "message": json.dumps([{"text": result}], ensure_ascii=False),
    }) for index, result in enumerate(results)]
    fold = "\n".join(json.dumps({
        "kind": "tool_call",
        "content": [json.dumps({"tool": "graph_search", "result": [result]}, ensure_ascii=False)],
    }, ensure_ascii=False) for result in results)
    subjects.append(model(9, [{"role": "user", "content": escape(fold)}]))
    shown, did = _span_items(subjects + tool_spans, {})
    original = replace(projection, shown=shown, did=did)
    fitted = fit_projection(original, {})
    assert tuple(evidence_text(item, fitted) for item in fitted.shown) == tuple(
        item.text for item in original.shown)
    assert tuple(evidence_text(item, fitted) for item in fitted.did) == tuple(
        item.text for item in original.did)
    rendered = render_user_input("Generated evidence criterion.", fitted)
    assert len(rendered.message.encode()) < projection_budget(fitted)
    assert "tool result quoted in nested JSON and XML" in rendered.message
    assert ',"nested_json"]' not in rendered.message
    assert all(sum(result in item.text for item in fitted.earlier) == 1 for result in results)


async def test_repeated_failed_calls_fit_the_judge_with_exact_evidence_and_citations(projection):
    from evals.judge import CanonicalJudge
    from evals.projection import (
        _span_items,
        evidence_text,
        fit_projection,
        projection_budget,
        projection_size,
    )

    shared = {
        "error_type": "GeneratedFailure", "note": 'Generated result with a "quoted" value. ' * 2,
        "result": "Fixture evidence says the request did not complete. " * 2,
    }
    spans = [{
        "span_id": f"generated-{index}", "name": "generated_read",
        "attributes": {"gen_ai.tool.name": "generated_read", "toolUseId": str(index)},
        "start_time": index, "end_time": index + 1, "status": "StatusCode.ERROR",
        "events": [{"name": "tool_finished", "timestamp": index, "attributes": shared}],
    } for index in range(750)]
    sources = {}
    _, did = _span_items(spans, sources)
    original = replace(projection, did=did, facts=(EvidenceItem("db:filler", "x" * 290_000),))
    original_sources = sources.copy()
    assert projection_size(original) - projection_budget(original) >= 26_117

    fitted = fit_projection(original, sources)
    assert [evidence_text(item, fitted) for item in fitted.did] == [item.text for item in did]
    assert [item.citation for item in fitted.did] == [item.citation for item in did]
    assert all(dict(item.fields)["status"] == "error" for item in fitted.did)
    assert all(sources[item.citation] is original_sources[item.citation] for item in fitted.did)

    judge = CanonicalJudge(base_url="http://unused.invalid", api_key="generated", model="generated")
    try:
        body, rendered = judge.request_body("Generated evidence criterion.", fitted)
    finally:
        await judge.aclose()
    assert original.emitted_ids <= rendered.citation_ids
    assert len(json.dumps(body, ensure_ascii=False).encode()) <= projection_budget(fitted)


async def test_long_followup_tool_loop_fits_and_keeps_each_request_and_call(projection):
    from evals.judge import CanonicalJudge
    from evals.projection import _span_items, fit_projection, original_evidence, projection_budget

    def span(citation, attrs, events, *, status="StatusCode.OK"):
        return {"span_id": citation, "name": "generated", "attributes": attrs, "status": status,
                "start_time": len(spans), "end_time": len(spans) + 1, "events": events}

    history = [
        {"role": "system", "content": "Generated system instructions. " * 620},
        {"role": "user", "content": [{"type": "text", "text": "Generated request. " * 2700}]},
    ]
    catalogue = [{"type": "function", "function": {"name": f"generated_{i}",
                  "description": f"Tool reference {i}. " * 70}} for i in range(37)]
    spans = []
    for turn in range(17):
        body = {"tools": catalogue, "messages": history}
        request = {"name": "nora.model.request", "attributes": {
            "nora.model.request.body": json.dumps(body, ensure_ascii=False)}}
        reasoning = f"Generated reasoning {turn} with a quoted observation. " * 86
        choice = {"name": "model_response_choice", "attributes": {"reasoning": reasoning}}
        spans.append(span(f"model-{turn}", {"gen_ai.operation.name": "chat"}, [request, choice]))
        calls, replies = [], []
        for index in range(2 if turn else 7):
            call_id = f"generated-call-{turn}-{index}"
            args = json.dumps({"query": call_id})
            calls.append({"id": call_id, "type": "function",
                          "function": {"name": "generated_read", "arguments": args}})
            result = "\n".join(
                f"{call_id} result line {i} with ‘quoted evidence’." for i in range(52))
            replies.append({"role": "tool", "tool_call_id": call_id, "content": result})
            payload = json.dumps([{"text": result}], ensure_ascii=False)
            attrs = {"gen_ai.tool.name": "generated_read", "gen_ai.tool.call.arguments": args}
            events = [{"name": "gen_ai.choice", "attributes": {"message": payload}}]
            status = "StatusCode.ERROR" if index == 0 else "StatusCode.OK"
            spans.append(span(call_id, attrs, events, status=status))
        history.append({"role": "assistant", "reasoning": reasoning, "tool_calls": calls})
        history.extend(replies)
    sources = {}
    shown, did = _span_items(spans, sources)
    original = replace(projection, shown=shown, did=did)

    fitted = fit_projection(original, sources)
    assert len(fitted.shown) == 17 and len(fitted.did) == 56
    assert [original_evidence(i, fitted) for i in fitted.shown] == list(shown)
    assert [original_evidence(i, fitted) for i in fitted.did] == list(did)
    assert sum(dict(i.fields).get("status") == "error" for i in fitted.did) == 17
    assistants = [item for item in fitted.earlier if item.text.startswith('{"role": "assistant"')]
    assert assistants and sum("tool_calls" in item.text for item in assistants) >= 15

    judge = CanonicalJudge(base_url="http://unused.invalid", api_key="generated", model="generated")
    try:
        body, rendered = judge.request_body("Generated evidence criterion.", fitted)
    finally:
        await judge.aclose()
    assert original.emitted_ids <= rendered.citation_ids
    assert len(json.dumps(body, ensure_ascii=False).encode()) <= projection_budget(fitted)


def test_relay_fits_with_overlapping_room_catalogues_and_follow_up_replies(projection):
    from evals.projection import evidence_text, fit_projection, projection_budget, projection_size

    # The Signal-to-WhatsApp rehearsal used 46 and 44 tools, with 44 in common.
    shared_tools = [
        {"type": "function", "function": {"name": f"generated_{index}", "parameters": {
            "type": "object", "properties": {f"field_{number}": {
                "type": "string", "description": f"Generated tool {index} field {number}.",
            } for number in range(12)},
        }}} for index in range(44)
    ]
    origin_only = [{"type": "function", "function": {"name": name}}
                   for name in ("room_list", "room_send")]
    origin_tools = [*origin_only[:1], *shared_tools[:20], *origin_only[1:], *shared_tools[20:]]

    def context(room, topic):
        message = f"關於{topic}嘅行程，大家想再確認集合安排同時間。" * 45
        transcript = "\n".join(f'<m i="{index}">{message}</m>' for index in range(20))
        return [
            {"role": "system", "content": f"Generated instructions for {room}. " * 780},
            {"role": "user", "content": [{"type": "text", "text":
                                          f"<transcript>{transcript}</transcript>"}]},
        ]

    origin = context("Signal", "行山")
    destination = context("WhatsApp", "聚餐")
    calls = [
        ("room_list", {}, '{"status":"ok","rooms":[{"room":"WhatsApp"}]}'),
        ("room_send", {"room": "WhatsApp", "text": "We will arrive late."}, '{"status":"ok"}'),
        ("reply_send", {"text": "I passed it on.", "more": True}, "sent"),
        ("reply_send", {"text": "They know when to expect us.", "more": True}, "sent"),
        ("reply_send", {"text": "See you later."}, "sent"),
    ]

    def request(index, messages, catalogue):
        return EvidenceItem(f"sp:{index}:shown:0", json.dumps({
            "messages": messages, "tools": catalogue,
        }, ensure_ascii=False), (("type", "model_request"),))

    shown, did = [], []
    for index, (name, arguments, result) in enumerate(calls):
        shown.append(request(index, origin, origin_tools))
        did.append(_span(name, index, arguments))
        call = {"id": str(index), "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}
        origin.extend((
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": str(index), "content": result},
        ))
    shown.insert(2, request("destination", destination, shared_tools))
    did.insert(2, _span("reply_send", "destination", {"text": "We will arrive late."}))
    original = replace(projection, shown=tuple(shown), did=tuple(did))

    fitted = fit_projection(original, {})
    assert projection_size(fitted) <= projection_budget(fitted)
    assert tuple(evidence_text(item, fitted) for item in fitted.shown) == tuple(
        item.text for item in original.shown)
    assert tools(fitted, {"args_include": {"room_send": ["WhatsApp"]}},
                 semantic_now_ms=NOW).verdict == PASS


def _model_turn(span_id: str, pass_id: str, size: int) -> tuple[EvidenceItem, EvidenceItem]:
    chunk = f"reflection-{span_id}-{pass_id}-"
    body = (chunk * ((size // len(chunk)) + 1))[:size]
    shown = EvidenceItem(
        f"sp:{span_id}:shown:0",
        json.dumps({"messages": [{"role": "user", "content": body}]}),
        (("type", "model_request"),),
    )
    did = EvidenceItem(
        f"sp:{span_id}",
        json.dumps({"name": "chat", "attributes": {"wake.pass_id": pass_id}, "events": []}),
        (("type", "model"),),
    )
    return shown, did


def _window_outcome(
    wakes: list[tuple[str, str]], *, listed: list[str] | None = None,
) -> EvidenceItem:
    rows = [{"pass_id": pid, "at_ms": NOW + i, "item_count": 1, "state": state}
            for i, (pid, state) in enumerate(wakes)]
    passes = listed if listed is not None else [pid for pid, _ in wakes]
    payload = {"receipt": {"wakes": rows, "window_passes": passes}, "text": ""}
    return EvidenceItem(
        "bnd:win", json.dumps(payload), (("type", "settlement"), ("state", "settled")), NOW,
    )


def test_projection_budget_scales_with_captured_turns_and_refuses_oversized_evidence(projection):
    from evals.projection import (
        MAX_PROJECTION_BYTES,
        fit_projection,
        projection_budget,
        projection_size,
    )
    from nora.subject.eval_evidence import EvidenceError

    turns = [_model_turn(f"s{i}", f"wake:{i}", 120_000) for i in range(3)]
    shown_three = tuple(s for s, _ in turns)
    did_three = tuple(d for _, d in turns)

    # A direct turn gives two extra requests 8 KiB each, short of what they need here.
    non_window = replace(projection, did=did_three, shown=shown_three)
    assert projection_budget(non_window) == MAX_PROJECTION_BYTES + 2 * 8 * 1024
    with pytest.raises(EvidenceError, match="projection exceeds the evidence budget"):
        fit_projection(non_window, {})

    # A window whose one closed reflection has one model turn keeps MAX_PROJECTION_BYTES.
    single_wake = replace(
        projection,
        did=did_three,
        outcome=_window_outcome([("wake:0", "closed")]),
        shown=shown_three,
    )
    assert projection_budget(single_wake) == MAX_PROJECTION_BYTES
    with pytest.raises(EvidenceError, match="projection exceeds the evidence budget"):
        fit_projection(single_wake, {})

    # A window scales by model turns of closed reflections with request evidence.
    three_wake = replace(
        projection,
        did=did_three,
        outcome=_window_outcome([(f"wake:{i}", "closed") for i in range(3)]),
        shown=shown_three,
    )
    assert projection_budget(three_wake) == 3 * MAX_PROJECTION_BYTES
    fitted = fit_projection(three_wake, {})
    assert projection_size(fitted) <= projection_budget(fitted)

    # Small tool evidence is allowed in full either way.
    tool = _span("graph_search", 1, {"query": "x"})
    with_tool = replace(three_wake, did=(*did_three, tool))
    single_tool = replace(single_wake, did=(*did_three, tool))
    assert (projection_budget(with_tool) - 3 * MAX_PROJECTION_BYTES
            == projection_budget(single_tool) - MAX_PROJECTION_BYTES)

    # Exceeding 3 * MAX_PROJECTION_BYTES still fails closed.
    big = [_model_turn(f"b{i}", f"wake:{i}", MAX_PROJECTION_BYTES + 20_000) for i in range(3)]
    oversized = replace(
        projection,
        did=tuple(d for _, d in big),
        outcome=_window_outcome([(f"wake:{i}", "closed") for i in range(3)]),
        shown=tuple(s for s, _ in big),
    )
    with pytest.raises(EvidenceError, match="projection exceeds the evidence budget"):
        fit_projection(oversized, {})


def test_projection_budget_counts_only_turns_of_closed_reflections_with_requests(projection):
    from evals.projection import MAX_PROJECTION_BYTES, projection_budget

    # A released turn does not count; the closed reflection's two turns do.
    rel_turn = _model_turn("rel-0", "wake:rel", 4_000)
    closed_turn_a = _model_turn("cl-0", "wake:closed-0", 4_000)
    closed_turn_b = _model_turn("cl-1", "wake:closed-0", 4_000)
    released_plus_closed = replace(
        projection,
        outcome=_window_outcome([("wake:rel", "released"), ("wake:closed-0", "closed")]),
        shown=(rel_turn[0], closed_turn_a[0], closed_turn_b[0]),
        did=(rel_turn[1], closed_turn_a[1], closed_turn_b[1]),
    )
    assert projection_budget(released_plus_closed) == 2 * MAX_PROJECTION_BYTES

    # A closed wake without matching request evidence adds nothing.
    missing_request = replace(
        projection,
        outcome=_window_outcome([("wake:closed-0", "closed"), ("wake:closed-1", "closed")]),
        shown=(closed_turn_a[0], closed_turn_b[0]),
        did=(closed_turn_a[1], closed_turn_b[1]),
    )
    assert projection_budget(missing_request) == 2 * MAX_PROJECTION_BYTES

    # Three turns across two closed wakes, plus a released turn, count three.
    closed_second = _model_turn("cl-2", "wake:closed-1", 4_000)
    two_closed = replace(
        projection,
        outcome=_window_outcome([
            ("wake:rel", "released"), ("wake:closed-0", "closed"), ("wake:closed-1", "closed"),
        ]),
        shown=(rel_turn[0], closed_turn_a[0], closed_turn_b[0], closed_second[0]),
        did=(rel_turn[1], closed_turn_a[1], closed_turn_b[1], closed_second[1]),
    )
    assert projection_budget(two_closed) == 3 * MAX_PROJECTION_BYTES


def test_direct_budget_counts_model_spans_once_and_preserves_the_stimulus_ceiling(projection):
    from evals.projection import MAX_PROJECTION_BYTES, projection_budget

    turns = [_model_turn(f"s{i}", "tag:generated", 40) for i in range(40)]
    first_request, first_span = turns[0]
    retry = replace(first_request, citation="sp:s0:shown:1")
    unmatched, _ = _model_turn("unmatched", "tag:generated", 40)
    single = replace(projection, shown=(first_request, retry, unmatched), did=(first_span,))
    assert projection_budget(single) == MAX_PROJECTION_BYTES

    shown, did = map(tuple, zip(*turns, strict=True))
    long = replace(projection, shown=shown, did=did)
    assert projection_budget(long) == 2 * MAX_PROJECTION_BYTES
    large_tool = _span("graph_search", "big", {"query": "x" * (4 * MAX_PROJECTION_BYTES)})
    assert projection_budget(replace(long, did=(*did, large_tool))) == 4 * MAX_PROJECTION_BYTES


def test_graph_evidence_keeps_a_late_counterexample_and_omits_free_text():
    head = {
        "state": "ended", "ending": "achieved", "trigger": {"kind": "time",
            "at": "2026-09-28T12:00:00+00:00", "zone": "UTC", "description": "private"},
        "done_when_form": "act_event", "done_when": {"own_delivery": True},
        "witness": "delivery", "delivered": True, "body": "private",
    }
    rows = [{**head, "id": str(i)} for i in range(80)]
    rows[-1].update(ending="dropped", witness=None, delivered=False,
                    done_when={"condition": "private"})
    spec = {"states": ["ended"], "ending": "achieved", "delivered": True}
    result = intentions(rows, spec, no_open=False)
    assert result.failed_predicate == "ending"
    assert len(result.rows) == 64 and result.rows_omitted == 16
    assert result.rows[-1] == {
        "id": "79", "state": "ended", "ending": "dropped", "due_at_ms": NOW,
        "own_delivery": False, "witness": None, "delivered": False,
    }
    assert "private" not in json.dumps(result.rows)



@pytest.mark.parametrize(("states", "asks", "shared", "failure"), [
    (("open", "ended"), (["a"], ["a"]), False, None),
    (("open", "open"), (["a"], ["b"]), False, "due_at_ms"),
    (("open", "open"), (["a"], ["b"]), True, None),
    (("open", "open"), (["a"], ["a", "b"]), True, "due_at_ms"),
    (("open", "open"), (None, None), True, "due_at_ms"),
    (("open", "open"), (["a"], []), True, "due_at_ms"),
    (("ended",), (["a"],), False, "states"),
])
def test_only_a_shared_slot_holds_one_open_reminder_per_ask(states, asks, shared, failure):
    rows = [{
        "id": str(index), "state": state, "ask_ids": cited,
        "ending": "dropped" if state == "ended" else None,
        "trigger": {"kind": "time", "at": "2026-09-28T12:00:00+00:00", "zone": "UTC"},
        "done_when_form": "act_event", "done_when": {"own_delivery": True},
    } for index, (state, cited) in enumerate(zip(states, asks, strict=True))]
    spec = {"states": ["open"], "due_at_ms": [NOW], "done_when": "own_delivery",
            "shared_due_at_ms": [NOW] if shared else []}
    assert intentions(rows, spec, no_open=False).failed_predicate == failure
