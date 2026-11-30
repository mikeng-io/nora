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
