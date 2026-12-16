"""A model span's input is `shown`; `did` carries only what the model and its tools did."""

import json

import pytest

from evals.projection import _settlement, _span_items
from nora.subject.eval_evidence import EvidenceError

BODY = json.dumps({"messages": [{"role": "user", "content": "generated input " * 40}]})


def _model(span_id: str, *, tool: str | None = None) -> dict:
    attributes = {"gen_ai.operation.name": "chat", "gen_ai.input.messages": BODY,
                  "gen_ai.tool.definitions": "[generated definitions]"}
    events = [
        {"name": "gen_ai.system.message", "attributes": {"content": "generated system"}},
        {"name": "gen_ai.user.message", "attributes": {"content": "generated user"}},
        {"name": "nora.model.request", "attributes": {"nora.model.request.body": BODY}},
        {"name": "gen_ai.choice", "attributes": {"message": "generated answer"}},
        {"name": "call_finished", "attributes": {}},
    ]
    if tool:
        attributes = {"gen_ai.tool.name": tool, "gen_ai.tool.call.arguments": '{"q": 1}'}
        events = [{"name": "gen_ai.tool.message", "attributes": {"content": '{"q": 1}'}}]
    return {"span_id": span_id, "name": "span", "attributes": attributes, "events": events,
            "status": "StatusCode.OK", "start_time": 1, "end_time": 2}


def test_a_model_spans_input_is_shown_once_and_not_repeated_in_did():
    shown, did = _span_items([_model("0000000000000001")], {})
    assert [item.text for item in shown] == [BODY]
    payload = json.loads(did[0].text)
    assert "generated input" not in did[0].text
    assert [event["name"] for event in payload["events"]] == [
        "nora.model.request", "gen_ai.choice", "call_finished"]
    assert payload["events"][0]["attributes"] == {}
    assert "gen_ai.input.messages" not in payload["attributes"]


def test_a_tool_spans_arguments_stay_in_did_for_the_tools_check():
    _, did = _span_items([_model("0000000000000002", tool="generated_read")], {})
    payload = json.loads(did[0].text)
    assert payload["attributes"]["gen_ai.tool.call.arguments"] == '{"q": 1}'
    assert [event["name"] for event in payload["events"]] == ["gen_ai.tool.message"]


def test_a_closed_wake_settles_typed_and_an_unknown_settlement_is_refused():
    row = {"state": "settled", "receipt": {"wake": "generated"}, "at_ms": 1}
    item = _settlement(row, "bnd:generated")
    assert dict(item.fields) == {"type": "settlement", "state": "settled"}
    with pytest.raises(EvidenceError, match="invalid stimulus settlement"):
        _settlement({**row, "state": "generated-state"}, "bnd:generated")


def _window_row(kind, span_id, parent, trace, **attributes):
    return {"kind": kind, "span_id": span_id, "parent_span_id": parent, "trace_id": trace,
            "order": int(span_id, 16), "start_time": int(span_id, 16), "end_time": 9,
            "name": "span", "attributes": attributes, "events": [], "status": "StatusCode.OK"}


def _trace_rows(*spans):
    """Each (span id, parent, trace, attributes) as started then finished."""
    return [row for kind in ("span_started", "span_finished")
            for span_id, parent, trace, attributes in spans
            for row in [_window_row(kind, span_id, parent, trace, **attributes)]]


def _context(span_id: str, trace: int = 0xA):
    from opentelemetry.trace import SpanContext, TraceFlags

    return SpanContext(trace, int(span_id, 16), False, TraceFlags(1))


BIND = {"nora.bridge.event_id": "generated-event"}


def test_a_bound_trace_enters_at_its_roots_so_a_judge_subtree_stays_out():
    from evals.projection import _subject_window

    a, b = f"{0xA:032x}", f"{0xB:032x}"
    rows = _trace_rows(
        ("0000000000000001", None, a, {}),
        ("0000000000000002", None, b, BIND),
        ("0000000000000003", "0000000000000002", b, {"nora.model.role": "judge"}),
        ("0000000000000004", "0000000000000003", b, {}),
        ("0000000000000005", "0000000000000002", b, {}),
    )
    ordered, bound = _subject_window(rows, _context("0000000000000001"), BIND)
    assert {row["span_id"] for row in ordered} == {
        "0000000000000001", "0000000000000002", "0000000000000005"}
    assert {row["span_id"] for row in bound} == {row["span_id"] for row in ordered}


def test_the_stimulus_own_trace_is_never_bound_wholesale_by_an_attribute():
    from evals.projection import _subject_window

    a = f"{0xA:032x}"
    rows = _trace_rows(
        ("0000000000000001", None, a, {}),
        ("0000000000000002", "0000000000000001", a, BIND),
        ("0000000000000003", None, a, {}),
    )
    ordered, _ = _subject_window(rows, _context("0000000000000001"), BIND)
    assert {row["span_id"] for row in ordered} == {"0000000000000001", "0000000000000002"}


def test_a_wake_trace_binds_by_the_pass_id_production_emits():
    from evals.frontdoor import Admitted, Settled, binding
    from evals.projection import _subject_window

    a, b = f"{0xA:032x}", f"{0xB:032x}"
    rows = _trace_rows(
        ("0000000000000001", None, a, {}),
        ("0000000000000002", None, b, {"nora.tag_id": "wake:generated"}),
        ("0000000000000003", "0000000000000002", b, {"wake.pass_id": "wake:generated"}),
        ("0000000000000004", None, f"{0xC:032x}", {"nora.tag_id": "wake:other"}),
    )
    bind = binding(Admitted(None, {"id": "generated-event"}, []),
                   Settled("settled", {"wake": "wake:generated", "graph": "g"}))
    ordered, _ = _subject_window(rows, _context("0000000000000001"), bind)
    assert {row["span_id"] for row in ordered} == {
        "0000000000000001", "0000000000000002", "0000000000000003"}


def test_a_default_chat_span_without_the_nora_request_keeps_its_input_in_shown():
    span = _model("0000000000000007")
    span["events"] = [event for event in span["events"] if event["name"] != "nora.model.request"]
    span["attributes"] = {"gen_ai.operation.name": "chat"}
    shown, did = _span_items([span], {})
    assert [json.loads(item.text)["event"] for item in shown] == [
        "gen_ai.system.message", "gen_ai.user.message"]
    assert "generated system" in shown[0].text and "generated user" in shown[1].text
    assert [event["name"] for event in json.loads(did[0].text)["events"]] == [
        "gen_ai.choice", "call_finished"]


def _lifecycle(span_id: str) -> dict:
    return {"span_id": span_id, "name": "cycle", "status": "StatusCode.OK", "start_time": 1,
            "end_time": 2, "attributes": {}, "events": [
                {"name": "gen_ai.user.message", "attributes": {"content": "generated user"}},
                {"name": "call_finished", "attributes": {}}]}


def test_a_lifecycle_spans_messages_are_dropped_only_where_a_model_span_showed_them():
    alone = _span_items([_lifecycle("0000000000000008")], {})[1]
    assert "generated user" in alone[0].text
    paired = _span_items([_model("0000000000000009"), _lifecycle("000000000000000a")], {})[1]
    assert "generated user" not in paired[1].text


def test_a_streamed_model_span_keeps_one_transport_response_per_attempt():
    span = _model("000000000000000b")
    chunk = {"name": "transport_response",
             "attributes": {"transport_attempt_id": "t1", "status": 200}}
    span["events"] = [
        {"name": "transport_started", "attributes": {"transport_attempt_id": "t1"}},
        *[{**chunk, "attributes": {**chunk["attributes"], "seq": n}} for n in range(1000)],
        {"name": "model_response_choice", "attributes": {"message": "generated answer"}},
        {"name": "transport_finished", "attributes": {"transport_attempt_id": "t1", "status": 200}},
    ]
    payload = json.loads(_span_items([span], {})[1][0].text)
    responses = [e for e in payload["events"] if e["name"] == "transport_response"]
    assert [e["attributes"]["seq"] for e in responses] == [999]
    assert [e["name"] for e in payload["events"]] == [
        "transport_started", "transport_response", "model_response_choice", "transport_finished"]


def test_window_room_messages_render_chronologically_with_rooms_media_handles_and_revocation():
    from zoneinfo import ZoneInfo

    from evals.judge import render_user_input
    from evals.projection_schema import EvidenceItem, Projection
    from evals.window_stimulus import WindowMessage, format_room_messages

    visible_sha = "a1b2c3d4" * 8
    revoked_sha = "f0e1d2c3" * 8
    messages = [
        WindowMessage(
            id=20, platform="discord", conversation_id="room-b", ts=1_790_440_000_000,
            is_nora=True, person_id=None, sender_name="", body="Reminder sent.",
        ),
        WindowMessage(
            id=10, platform="signal", conversation_id="room-a", ts=1_790_430_000_000,
            is_nora=False, person_id="p-alice", sender_name="raw-handle",
            body=f"Photo [image {revoked_sha[:6]}] and keep",
            media=((visible_sha, "image/jpeg"), (revoked_sha, "image/png")),
        ),
    ]
    items = format_room_messages(
        messages,
        names={"p-alice": "Alice"},
        display_name="Nora",
        tz=ZoneInfo("Asia/Hong_Kong"),
        room_labels={("signal", "room-a"): "Group A", ("discord", "room-b"): "Channel B"},
        revoked_media=frozenset({revoked_sha}),
    )
    assert [item.citation for item in items] == ["db:message:10", "db:message:20"]
    assert dict(items[0].fields) == {
        "type": "room_message", "room": "Group A", "platform": "signal",
    }
    assert dict(items[1].fields) == {
        "type": "room_message", "room": "Channel B", "platform": "discord",
    }
    assert f"[image {visible_sha[:6]}]" in items[0].text
    assert revoked_sha[:6] not in items[0].text
    assert "Alice" in items[0].text and "raw-handle" not in items[0].text
    assert "Nora" in items[1].text

    projection = Projection(
        scope=(), stimulus=EvidenceItem("bnd:s", "{}", at_ms=1_790_420_000_000),
        shown=(), facts=items, did=(), happened=(), outcome=None,
        final=EvidenceItem("bnd:f", ""), earlier=(),
    )
    rendered = render_user_input("check room messages", projection)
    given = rendered.message.split("<given", 1)[1].split("</given>", 1)[0]
    assert given.index('id="db:message:10"') < given.index('id="db:message:20"')
    assert {"db:message:10", "db:message:20"} <= rendered.citation_ids


def test_only_explicit_message_ids_request_history_from_the_judge_note():
    from evals.window_stimulus import note_message_ids

    note = ("Messages 3, 5 and 8 at 09:16. See message #3 and message ID 12: check. "
            "In 2026-09-27, message 09:16 and message 2026-10-01 are dates or times.")
    assert note_message_ids(note) == (3, 5, 8, 12)
