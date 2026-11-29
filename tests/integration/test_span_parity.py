"""Native-span parity with the eval hook record, against a local wire protocol."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from opentelemetry import trace
from pydantic import BaseModel
from strands import tool

from nora.agent import factory
from nora.agent.surface import deferred_surface
from nora.subject.eval_evidence import EvidenceError, validate_events
from nora.subject.sandbox import eval_host_lock
from tests.integration.eval_observability_env import (
    _completion,
    _invoke_with_responder,
    _predispatch_cancel,
    _raw_completion,
    _structured_stream,
    _tool_round,
    capture,
    model_round_trip,
    rows,
)
from tests.integration.eval_observability_env import (
    evidence_root as evidence_root,
)

_COMPLEX_ATTRIBUTES = {
    "response",
    "headers",
    "tool",
    "result",
    "tool_calls",
    "nora.model.request.body",
    "nora.tools.surface",
}
_FINISH_REASONS = {"stop", "tool_calls", "function_call", "length"}

_FACT_ROWS_BY_CASE = {
    "normal_tool": {"F2", "F3", "F6", "F9", "F10", "F12"},
    "hook_veto": {"F7a"},
    "arg_validation_refusal": {"F6", "F7b"},
    "domain_refusal": {"F6"},
    "predispatch_cancel": {"F4"},
    "length_truncation": {"F11", "F12"},
    "retry": {"F5", "F9", "F12"},
    "reasoning_carry": {"F8"},
    "request_custody": {"F1", "F9", "F12"},
    "catalogue_deferred": {"F13"},
    "structured_stream": {"F12"},
    "raw_completion": {"F12"},
}


def _decode(attributes: dict[str, Any]) -> dict[str, Any]:
    decoded = dict(attributes)
    for key in _COMPLEX_ATTRIBUTES:
        if isinstance(decoded.get(key), str):
            decoded[key] = json.loads(decoded[key])
    return decoded


def _spans(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in events if row["kind"] == "span_finished"]


def _native(events: list[dict[str, Any]], name: str) -> list[tuple[dict, dict[str, Any]]]:
    return [
        (span, _decode(event["attributes"]))
        for span in _spans(events)
        for event in span["events"]
        if event["name"] == name
    ]


def _hooks(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [row for row in events if row["kind"] == kind]


def _same_fields(hook: dict[str, Any], native: dict[str, Any], fields: list[str]) -> None:
    for field in fields:
        assert native.get(field) == hook.get(field), field


def _native_for_attempt(events: list[dict[str, Any]], name: str, attempt: str) -> tuple[dict, dict]:
    matches = [
        (span, attrs) for span, attrs in _native(events, name) if attrs.get("attempt_id") == attempt
    ]
    assert len(matches) == 1, (name, attempt, matches)
    return matches[0]


def _assemble_wire_choices(responses: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Independently assemble the hook stream's wire choices for comparison."""
    assembled: dict[str, dict[int, dict[str, Any]]] = {}
    for row in responses:
        response_id = row["response_id"]
        choices = assembled.setdefault(response_id, {})
        for wire_choice in row["response"].get("choices") or []:
            index = int(wire_choice.get("index") or 0)
            choice = choices.setdefault(
                index,
                {
                    "index": index,
                    "role": "",
                    "content": "",
                    "reasoning_content": "",
                    "reasoning": "",
                    "tool_calls": {},
                    "finish_reason": "",
                },
            )
            part = wire_choice.get("delta") or wire_choice.get("message") or {}
            if part.get("role"):
                choice["role"] = part["role"]
            for key in ("content", "reasoning_content", "reasoning"):
                if isinstance(part.get(key), str):
                    choice[key] += part[key]
            for position, call in enumerate(part.get("tool_calls") or []):
                tool_index = int(call.get("index") if call.get("index") is not None else position)
                tool_call = choice["tool_calls"].setdefault(
                    tool_index,
                    {
                        "index": tool_index,
                        "id": "",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if call.get("id"):
                    tool_call["id"] += call["id"]
                function = call.get("function") or {}
                if function.get("name"):
                    tool_call["function"]["name"] += function["name"]
                if function.get("arguments"):
                    tool_call["function"]["arguments"] += function["arguments"]
            if wire_choice.get("finish_reason"):
                choice["finish_reason"] = wire_choice["finish_reason"]
    return {
        response_id: [
            {
                **choice,
                "tool_calls": [choice["tool_calls"][i] for i in sorted(choice["tool_calls"])],
            }
            for _, choice in sorted(choices.items())
        ]
        for response_id, choices in assembled.items()
    }


def _assert_transport_parity(events: list[dict[str, Any]], requests: list[dict[str, Any]]) -> None:
    native_starts = [attrs for _, attrs in _native(events, "transport_started")]
    native_finishes = [attrs for _, attrs in _native(events, "transport_finished")]
    native_responses = [attrs for _, attrs in _native(events, "transport_response")]
    hook_starts = _hooks(events, "transport_started")
    hook_finishes = _hooks(events, "transport_finished")
    assert len(native_starts) == len(hook_starts) == len(requests)
    assert len(native_finishes) == len(hook_finishes) == len(requests)
    for rows_ in (native_starts, native_finishes, hook_starts, hook_finishes):
        ids = [attrs.get("response_id") for attrs in rows_]
        assert len(ids) == len(set(ids))
        assert all(attrs.get("invocation_id") and attrs.get("attempt_id") for attrs in rows_)
        assert all(attrs.get("invocation_id") != "eval.run" for attrs in rows_)
    for rows_ in (native_starts, native_finishes, hook_starts, hook_finishes):
        wire_ids = [attrs.get("transport_attempt_id") for attrs in rows_]
        assert len(wire_ids) == len(set(wire_ids)) == len(requests)
        assert all(wire_ids)
    assert {attrs["response_id"] for attrs in native_starts} == {
        attrs["response_id"] for attrs in native_finishes
    }
    for attempt in {attrs["attempt_id"] for attrs in native_starts}:
        assert sum(attrs["attempt_id"] == attempt for attrs in native_starts) == 1
        assert sum(attrs["attempt_id"] == attempt for attrs in native_finishes) == 1
    for hook in hook_starts:
        native = next(
            attrs for attrs in native_starts if attrs.get("response_id") == hook.get("response_id")
        )
        _same_fields(hook, native, ["invocation_id", "attempt_id", "response_id"])
    for hook in hook_finishes:
        native = next(
            attrs
            for attrs in native_finishes
            if attrs.get("response_id") == hook.get("response_id")
        )
        _same_fields(
            hook,
            native,
            [
                "invocation_id",
                "attempt_id",
                "response_id",
                "error_type",
                "reasoning_availability",
                "latency_ns",
            ],
        )
    for response_id in {row["response_id"] for row in _hooks(events, "transport_response")}:
        hook_chunks = [
            row for row in _hooks(events, "transport_response") if row["response_id"] == response_id
        ]
        native_chunks = [
            attrs for attrs in native_responses if attrs.get("response_id") == response_id
        ]
        assert len(native_chunks) == len(hook_chunks)
        for hook, native in zip(hook_chunks, native_chunks, strict=True):
            _same_fields(
                hook,
                native,
                [
                    "invocation_id",
                    "attempt_id",
                    "response",
                    "response_id",
                    "headers",
                    "identity_availability",
                    "latency_ns",
                ],
            )
    expected = {key: choices for key, choices in
                _assemble_wire_choices(_hooks(events, "transport_response")).items() if choices}
    native_choices = [attrs for _, attrs in _native(events, "model_response_choice")]
    assert {attrs["response_id"] for attrs in native_choices} == set(expected)
    for response_id, expected_choices in expected.items():
        got = [attrs for attrs in native_choices if attrs["response_id"] == response_id]
        assert len(got) == len(expected_choices)
        for want, attrs in zip(expected_choices, got, strict=True):
            for field in (
                "index",
                "role",
                "content",
                "reasoning_content",
                "reasoning",
                "tool_calls",
                "finish_reason",
            ):
                assert attrs[field] == want[field], field
            assert attrs["wire_finish_reason"] == want["finish_reason"]
            assert attrs["finish_reason"] in _FINISH_REASONS
            assert attrs["response_id"]


def _assert_request_parity(events: list[dict[str, Any]], requests: list[dict[str, Any]]) -> None:
    hook_requests = [
        row for row in events if row["kind"] == "event" and row.get("name") == "nora.model.request"
    ]
    native = _native(events, "nora.model.request")
    assert len(native) == len(hook_requests) == len(requests)
    for hook, (span, attrs), request in zip(hook_requests, native, requests, strict=True):
        assert span["name"] == "chat"
        assert attrs["nora.model.request.body"] == request
        assert attrs["nora.model.request.body"] == json.loads(
            hook["attributes"]["nora.model.request.body"]
        )
        assert "authorization" not in attrs["nora.model.request.body"]
        assert "api_key" not in attrs["nora.model.request.body"]


def _assert_wire_bodies(events: list[dict[str, Any]], wire_bodies: list[str]) -> None:
    hook_bodies = [
        row["attributes"]["nora.model.request.body"]
        for row in events
        if row["kind"] == "event" and row.get("name") == "nora.model.request"
    ]
    native_bodies = [
        event["attributes"]["nora.model.request.body"]
        for span in _spans(events)
        for event in span["events"]
        if event["name"] == "nora.model.request"
    ]
    assert hook_bodies == wire_bodies
    assert native_bodies == wire_bodies


async def _capture_work(
    evidence_root, work: Callable[[], Awaitable[Any]], *, expect_evidence_error: bool = False
):
    with eval_host_lock() as fd:
        evidence = capture(fd)
        failure = None
        result = None
        try:
            with evidence.capture(trace.get_tracer_provider()):
                result = await work()
        except EvidenceError as exc:
            failure = exc
    if expect_evidence_error:
        assert failure is not None
    else:
        assert failure is None
    return evidence, result or {}, failure


async def _run_case(case: str, evidence_root):
    async def work():
        if case in {"normal_tool", "request_custody"}:
            requests = []
            await model_round_trip(
                requests, rounds=2, stream_chunks=2 if case == "normal_tool" else 0
            )
            return {"requests": requests}
        if case == "reasoning_carry":
            requests = []
            await model_round_trip(requests, sentinel="Generated reasoning", reasoning_prefill=True)
            return {"requests": requests}
        if case in {"hook_veto", "arg_validation_refusal", "domain_refusal"}:
            return await _tool_round(case)
        if case == "predispatch_cancel":
            return await _predispatch_cancel()
        if case == "retry":

            async def respond(request, index):
                if index == 1:
                    return httpx.Response(
                        429,
                        json={
                            "error": {"message": "generated throttle", "type": "rate_limit_error"}
                        },
                    )
                return _completion("generated retry answer")

            return await _invoke_with_responder(respond)
        if case == "length_truncation":

            async def respond(request, index):
                return _completion("generated partial", finish="length")

            return await _invoke_with_responder(respond)
        if case == "catalogue_deferred":

            @tool
            def deferred_number(value: int) -> str:
                """Return the next integer.

                Args:
                    value: Integer to increment.
                """
                return str(value + 1)

            surface = deferred_surface([deferred_number])

            async def respond(request, index):
                return _completion("catalogue answer")

            artifact = await _invoke_with_responder(
                respond, tools=surface.tools, leading_hooks=surface.hooks
            )
            artifact["surface"] = surface
            return artifact
        if case == "structured_stream":
            return await _structured_stream()
        if case == "raw_completion":
            return await _raw_completion()
        raise AssertionError(case)

    return await _capture_work(
        evidence_root, work, expect_evidence_error=case == "length_truncation"
    )


def _assert_normal_tool(events):
    invocation = next(row for row in events if row["kind"] == "invocation_started")
    agent_span = next(span for span in _spans(events) if span["span_id"] == invocation["span_id"])
    assert agent_span["name"].startswith("invoke_agent ")
    root_span = next(span for span in _spans(events) if span["name"] == "eval.run")
    assert agent_span["parent_span_id"] == root_span["span_id"]
    finish = next(row for row in events if row["kind"] == "invocation_finished")
    assert finish["span_id"] == invocation["span_id"] == agent_span["span_id"]
    assert finish["outcome"] == "end_turn"
    assert agent_span["end_time"] > agent_span["start_time"]
    chat_spans = [span for span in _spans(events) if span["name"] == "chat"]
    assert len(chat_spans) == 2
    for span in chat_spans:
        starts = [event for event in span["events"] if event["name"] == "transport_started"]
        assert len(starts) == 1 and starts[0]["attributes"].get("attempt_id")
        terminal, = [e["attributes"] for e in span["events"] if e["name"] == "transport_finished"]
        assert terminal.get("status") == 200 and "data: [DONE]" in terminal.get("body", "")
        assert span["attributes"]["gen_ai.usage.prompt_tokens"] == 12
        assert span["attributes"]["gen_ai.usage.completion_tokens"] == 3
        choice = next(event for event in span["events"] if event["name"] == "gen_ai.choice")
        assert choice["attributes"]["finish_reason"] in {"tool_use", "end_turn"}
    assert all(span["attributes"]["gen_ai.usage.total_tokens"] == 15 for span in chat_spans)
    assert all(span["attributes"]["nora.model.served"] == "generated-served" for span in chat_spans)
    assert all(
        span["attributes"]["nora.model.provider"] == "generated-provider" for span in chat_spans
    )
    tool_hook = next(row for row in events if row["kind"] == "tool_finished")
    tool_span = next(span for span in _spans(events) if span["name"].startswith("execute_tool "))
    assert tool_span["attributes"]["gen_ai.tool.name"] == tool_hook["tool"]["name"]
    assert tool_span["attributes"]["gen_ai.tool.call.id"] == tool_hook["tool"]["toolUseId"]
    input_event = next(
        event for event in tool_span["events"] if event["name"] == "gen_ai.tool.message"
    )
    assert json.loads(input_event["attributes"]["content"]) == tool_hook["tool"]["input"]
    output_event = next(event for event in tool_span["events"] if event["name"] == "gen_ai.choice")
    assert json.loads(output_event["attributes"]["message"]) == tool_hook["result"]["content"]
    assert tool_span["attributes"]["gen_ai.tool.status"] == tool_hook["result"]["status"]


def _assert_tool_refusal(case, events, artifact):
    if case == "domain_refusal":
        assert artifact["handler_calls"] == [5]
    else:
        assert artifact["handler_calls"] == []
    hook = next(row for row in events if row["kind"] == "tool_finished")
    if case == "hook_veto":
        started_hook = next(row for row in events if row["kind"] == "tool_started")
        span, native = _native_for_attempt(events, "tool_started", started_hook["attempt_id"])
        assert span["name"] == "execute_event_loop_cycle"
        _same_fields(started_hook, native, ["invocation_id", "attempt_id", "tool", "cancelled"])
        assert not any(span["name"].startswith("execute_tool ") for span in _spans(events))
        return
    if case == "domain_refusal":
        assert hook["result"]["status"] == "error"
        assert "generated_domain_refusal" in json.dumps(hook["result"])
        span = next(span for span in _spans(events) if span["name"].startswith("execute_tool "))
        output_event = next(event for event in span["events"] if event["name"] == "gen_ai.choice")
        assert json.loads(output_event["attributes"]["message"]) == hook["result"]["content"]
        return
    span, native = _native_for_attempt(events, "tool_finished", hook["attempt_id"])
    assert span["name"].startswith("execute_tool ")
    fields = ["invocation_id", "attempt_id", "tool", "result", "retry", "error_type"]
    if case == "arg_validation_refusal":
        fields.append("argument_validation")
    _same_fields(hook, native, fields)
    assert hook["result"]["status"] == "error"
    if case == "arg_validation_refusal":
        assert hook["argument_validation"] == "rejected_before_dispatch"
    else:
        assert "generated_domain_refusal" in json.dumps(hook["result"])
        output_event = next(event for event in span["events"] if event["name"] == "gen_ai.choice")
        assert json.loads(output_event["attributes"]["message"]) == hook["result"]["content"]


def _assert_predispatch(events, artifact):
    assert artifact["requests"] == []
    hook = next(row for row in events if row["kind"] == "call_cancelled")
    span, native = _native_for_attempt(events, "call_cancelled", hook["attempt_id"])
    assert span["name"] == "execute_event_loop_cycle"
    _same_fields(hook, native, ["invocation_id", "attempt_id", "reason"])
    started_hook = next(row for row in events if row["kind"] == "call_started"
                        and row["attempt_id"] == hook["attempt_id"])
    _, started = _native_for_attempt(events, "call_started", hook["attempt_id"])
    _same_fields(started_hook, started, ["invocation_id", "attempt_id", "call_id", "cancelled"])
    finished_hook = next(row for row in events if row["kind"] == "call_finished"
                         and row["attempt_id"] == hook["attempt_id"])
    _, finished = _native_for_attempt(events, "call_finished", hook["attempt_id"])
    assert finished_hook["cancelled"] is True
    _same_fields(finished_hook, finished, ["invocation_id", "attempt_id", "call_id", "cancelled"])
    assert finished["cancelled"] is True
    assert not any(
        row["kind"].startswith("transport_") and row.get("attempt_id") == hook["attempt_id"]
        for row in events
    )


def _assert_retry(events):
    finishes = [row for row in events if row["kind"] == "call_finished"]
    assert len(finishes) == 2
    assert finishes[0]["call_id"] == finishes[1]["call_id"]
    assert finishes[0]["attempt_id"] != finishes[1]["attempt_id"]
    assert finishes[0]["retry"] is True and finishes[0]["error_type"] == "ModelThrottledException"
    for hook in finishes:
        span, native = _native_for_attempt(events, "call_finished", hook["attempt_id"])
        assert span["name"] == "execute_event_loop_cycle"
        _same_fields(
            hook, native, ["invocation_id", "attempt_id", "call_id", "retry", "error_type"]
        )
    first_finish = next(row for row in events if row["kind"] == "transport_finished"
                        and row["attempt_id"] == finishes[0]["attempt_id"])
    assert first_finish["error_type"] == "RateLimitError"


@pytest.mark.parametrize("case", list(_FACT_ROWS_BY_CASE))
async def test_span_parity(case, evidence_root):
    evidence, artifact, _ = await _run_case(case, evidence_root)
    events = rows(evidence)
    if case != "predispatch_cancel":
        _assert_transport_parity(events, artifact["requests"])
    if case in {"normal_tool", "request_custody", "reasoning_carry"}:
        _assert_request_parity(events, artifact["requests"])
    if case in {"structured_stream", "raw_completion"}:
        _assert_wire_bodies(events, artifact["wire_bodies"])

    if case == "normal_tool":
        _assert_normal_tool(events)
    elif case in {"hook_veto", "arg_validation_refusal", "domain_refusal"}:
        _assert_tool_refusal(case, events, artifact)
    elif case == "predispatch_cancel":
        _assert_predispatch(events, artifact)
    elif case == "retry":
        _assert_retry(events)
    elif case == "length_truncation":
        choices = [attrs for _, attrs in _native(events, "model_response_choice")]
        assert choices and choices[0]["wire_finish_reason"] == "length"
        chat = next(span for span in _spans(events) if span["name"] == "chat")
        choice = next(event for event in chat["events"] if event["name"] == "gen_ai.choice")
        assert choice["attributes"]["finish_reason"] == "max_tokens"
        assert "truncated" in validate_events(events, require_terminal=False)["causes"]
    elif case == "reasoning_carry":
        carries = [row for row in events if row["kind"] == "reasoning_carry"]
        assert carries
        for hook in carries:
            span, native = _native_for_attempt(events, "reasoning_carry", hook["attempt_id"])
            assert span["name"] == "chat"
            _same_fields(hook, native, ["dropped_blocks"])
        assert all(
            row["reasoning_availability"] == "observed"
            for row in events
            if row["kind"] == "transport_finished"
        )
    elif case == "catalogue_deferred":
        hook = next(
            row
            for row in events
            if row["kind"] == "event" and row.get("name") == "nora.tools.surface"
        )
        native_rows = _native(events, "nora.tools.surface")
        assert len(native_rows) == 1
        span, attrs = native_rows[0]
        invocation = next(row for row in events if row["kind"] == "invocation_started")
        assert span["name"].startswith("invoke_agent ")
        assert span["span_id"] == invocation["span_id"]
        assert attrs["invocation_id"] == invocation["invocation_id"]
        assert attrs["nora.tools.surface"] == json.loads(hook["attributes"]["nora.tools.surface"])
        surface = attrs["nora.tools.surface"]
        assert surface["deferred"] == ["deferred_number"]
        assert surface["deferred_schemas"]["deferred_number"]["status"] == "ok"
    elif case == "structured_stream":
        assert getattr(artifact["result"], "content", "") == '{"value":6}'
        methods = {attrs["wire_method"] for _, attrs in _native(events, "model_response_choice")}
        assert methods == {"create", "parse"}
    elif case == "raw_completion":
        assert artifact["result"].content == '{"admit":true}'
        choices = [attrs for _, attrs in _native(events, "model_response_choice")]
        assert len(choices) == 1
        assert choices[0]["stream"] is False
        assert choices[0]["content"] == '{"admit":true}'
        assert choices[0]["reasoning"] == "generated raw reasoning"


@pytest.mark.asyncio
async def test_wire_custody_records_final_body_and_each_physical_attempt(evidence_root):
    from nora.app.raw_clients import _RelevanceGateModelClient

    wire_bodies = []

    async def respond(request):
        raw = request.content.decode()
        wire_bodies.append(raw)
        if len(wire_bodies) == 1:
            return httpx.Response(429, json={
                "error": {"message": "generated throttle", "type": "rate_limit_error"}
            })
        return _completion('{"admit":true}')

    async def work():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
            client = factory.create_client(
                base_url="https://generated.invalid/v1", api_key="generated",
                http_client=transport)
            client.max_retries = 1
            raw = _RelevanceGateModelClient(
                client=client, model="generated-model", max_tokens=100, temperature=0,
                timeout_seconds=5, reasoning_effort="none")
            try:
                return await raw.complete(system="Generated system", prompt="Generated prompt")
            finally:
                await client.close()

    evidence, result, _ = await _capture_work(evidence_root, work)
    events = rows(evidence)
    assert result.content == '{"admit":true}'
    assert len(wire_bodies) == 2
    _assert_wire_bodies(events, wire_bodies)
    starts = _hooks(events, "transport_started")
    finishes = _hooks(events, "transport_finished")
    assert len(starts) == len(finishes) == len(wire_bodies)
    wire_ids = [row.get("transport_attempt_id") for row in starts]
    assert len(wire_ids) == len(set(wire_ids)) == len(wire_bodies)
    assert all(wire_ids)
    assert [row.get("error_type") for row in finishes] == ["RateLimitError", None]
    assert [row.get("status") for row in finishes] == [429, 200]
    assert [json.loads(row["body"]).get("error", {}).get("message") for row in finishes] == [
        "generated throttle", None,
    ]


@pytest.mark.asyncio
async def test_structured_parse_outside_capture_exports_no_stale_or_private_wire(evidence_root):
    import evals.backbone as backbone

    class GeneratedSecret(BaseModel):
        value: str

    answers = iter((
        '{"value":"CAPTURED_STRUCTURED_PRIVATE"}',
        '{"value":"OUTSIDE_STRUCTURED_PRIVATE"}',
    ))

    async def respond(request):
        return _completion(next(answers))

    exporter = backbone._prefill_capture()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(
            base_url="https://generated.invalid/v1", api_key="generated", http_client=transport)
        model = factory.create_model_provider(
            model="generated-model", max_tokens=100, temperature=0, client=client,
            tool_choice="auto")

        async def parse(prompt):
            return [
                event async for event in model.structured_output(
                    GeneratedSecret, [{"role": "user", "content": [{"text": prompt}]}])
            ]

        _, captured, _ = await _capture_work(
            evidence_root, lambda: parse("CAPTURED_STRUCTURED_INPUT"))
        assert captured[-1]["output"].value == "CAPTURED_STRUCTURED_PRIVATE"
        exporter.clear()
        outside = await parse("OUTSIDE_STRUCTURED_INPUT")
        assert outside[-1]["output"].value == "OUTSIDE_STRUCTURED_PRIVATE"
        await client.close()
    span = next(span for span in exporter.get_finished_spans() if span.name == "chat")
    assert span.attributes.get("gen_ai.operation.name") == "chat"
    assert span.attributes.get("gen_ai.request.model") == "generated-model"
    assert not any(event.name.startswith("gen_ai.") for event in span.events)
    exported = json.dumps({
        "attributes": dict(span.attributes or {}),
        "events": [(event.name, dict(event.attributes or {})) for event in span.events],
    }, default=str)
    assert "CAPTURED_STRUCTURED_PRIVATE" not in exported
    assert "OUTSIDE_STRUCTURED_PRIVATE" not in exported
    assert "CAPTURED_STRUCTURED_INPUT" not in exported
    assert "OUTSIDE_STRUCTURED_INPUT" not in exported


def test_parity_matrix_covers_every_fact_row():
    assert set().union(*_FACT_ROWS_BY_CASE.values()) == {
        "F1", "F2", "F3", "F4", "F5", "F6", "F7a", "F7b",
        "F8", "F9", "F10", "F11", "F12", "F13",
    }


@pytest.mark.asyncio
async def test_eval_span_events_are_inert_outside_capture():
    import evals.backbone as backbone

    exporter = backbone._prefill_capture()
    exporter.clear()
    requests = []
    await model_round_trip(requests, sentinel="GENERATED_OUTSIDE_CAPTURE", reasoning_prefill=True)
    await _tool_round("hook_veto")
    validation = await _tool_round("arg_validation_refusal")
    assert validation["selected_tools"] != ["_ValidationObserver"]
    await _predispatch_cancel()

    @tool
    def outside_deferred(value: int) -> str:
        """Increment the supplied integer.

        Args:
            value: Integer to increment.
        """
        return str(value + 1)

    surface = deferred_surface([outside_deferred])

    async def catalogue_response(request, index):
        return _completion("outside catalogue answer")

    await _invoke_with_responder(
        catalogue_response, tools=surface.tools, leading_hooks=surface.hooks
    )
    await _structured_stream()
    spans = exporter.get_finished_spans()
    assert any(span.name == "chat" for span in spans)
    assert any(span.name.startswith("invoke_agent ") for span in spans)
    assert not any(
        event.name
        in {
            "nora.model.request",
            "call_started",
            "call_cancelled",
            "call_finished",
            "tool_started",
            "tool_finished",
            "transport_started",
            "transport_response",
            "transport_finished",
            "model_response_choice",
            "reasoning_carry",
            "nora.tools.surface",
        }
        for span in spans
        for event in span.events
    )


@pytest.mark.parametrize(("library", "bounded"), [("httpx", False), ("httpx2", False),
                                                 ("httpx2", True)])
async def test_sdk_owned_client_captures_redirect_on_a_url_mount(evidence_root, library, bounded):
    import importlib

    from nora.agent.punctuation import DashFreeOpenAIModel
    from nora.domain.run_budget import RunBudget, active_run_budget

    http = importlib.import_module(library)
    sent = []
    bodies = ['{"hop":"generated redirect"}',
              _completion('{"value":6}').content.decode()]

    def mounted(request):
        sent.append((str(request.url), request.content.decode()))
        if len(sent) == 1 and not bounded:
            return http.Response(307, headers={"location": "/v1/final"}, content=bodies[0])
        return http.Response(200, headers={"content-type": "application/json"}, content=bodies[1])

    def default(request):
        pytest.fail(f"default transport selected at {request.url}")

    class Result(BaseModel):
        value: int

    async def work():
        client = http.AsyncClient(
            transport=http.MockTransport(default), follow_redirects=True,
            mounts={"https://generated.invalid": http.MockTransport(mounted)},
        )
        provider = DashFreeOpenAIModel(
            model_id="generated-model", params={"max_tokens": 10},
            client_args={"base_url": "https://generated.invalid/v1", "api_key": "generated",
                         "http_client": client})
        return [event async for event in provider.structured_output(
            Result, [{"role": "user", "content": [{"text": "Generated mounted call"}]}])]

    budget = RunBudget(max_requests=1) if bounded else None
    token = active_run_budget.set(budget)
    try:
        evidence, result, _ = await _capture_work(evidence_root, work)
    finally:
        active_run_budget.reset(token)
    assert result[-1]["output"].value == 6
    assert [url.rsplit("/", 1)[-1] for url, _ in sent] == (
        ["completions"] if bounded else ["completions", "final"])
    if budget:
        assert (budget.requests, budget.input_tokens, budget.output_tokens) == (1, 12, 3)
        budget.finished()
    assert all(json.loads(body)["stream"] is False for _, body in sent)
    events = rows(evidence)
    _assert_wire_bodies(events, [body for _, body in sent])
    starts = _hooks(events, "transport_started")
    finishes = _hooks(events, "transport_finished")
    assert len(starts) == len(finishes) == len(sent)
    assert len({row["transport_attempt_id"] for row in starts}) == len(sent)
    assert [row.get("status") for row in finishes] == ([200] if bounded else [307, 200])
    assert [row["body"] for row in finishes] == (bodies[1:] if bounded else bodies)


@pytest.mark.asyncio
async def test_failed_http_attempt_keeps_status_type_and_body(evidence_root):
    sent = []
    async def respond(request):
        sent.append(request.content.decode())
        return httpx.Response(400, json={"error": {"message": "generated bad request"}})

    async def work():
        from openai import BadRequestError

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
            client = factory.create_client(base_url="https://generated.invalid/v1",
                                           api_key="generated", http_client=transport)
            from nora.app.raw_clients import _RelevanceGateModelClient
            raw = _RelevanceGateModelClient(client=client, model="generated-model",
                                           max_tokens=10, temperature=0, timeout_seconds=5,
                                           reasoning_effort="none")
            with pytest.raises(BadRequestError, match="generated bad request"):
                await raw.complete(system="Generated", prompt="Generated")

    evidence, _, _ = await _capture_work(evidence_root, work)
    events = rows(evidence)
    _assert_wire_bodies(events, sent)
    start, = _hooks(events, "transport_started")
    finish, = _hooks(events, "transport_finished")
    assert finish.get("status") == 400
    assert finish.get("error_type") == "BadRequestError"
    assert json.loads(finish["body"]) == {"error": {"message": "generated bad request"}}
    assert start["transport_attempt_id"] == finish["transport_attempt_id"]


async def test_sdk_owned_transport_observes_served_identity_without_capture():
    from tests.integration.eval_observability_env import sdk_owned_identity
    identities, result = await sdk_owned_identity()
    assert result and identities == [{"x-omniroute-model": "generated-served",
                                      "x-omniroute-provider": "generated-provider"}]
