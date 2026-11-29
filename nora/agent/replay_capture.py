"""Private replay lifecycle and transport capture. Inert outside eval capture."""

from __future__ import annotations

import contextvars
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, cast

from opentelemetry import context, trace
from pydantic import ValidationError
from strands.hooks import (
    AfterInvocationEvent,
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeInvocationEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookCallback,
    HookOrder,
    HookProvider,
    HookRegistry,
)
from strands.tools.decorator import DecoratedFunctionTool, FunctionToolMetadata
from strands.types.content import Message

from nora.obs.tracing import EVAL_EVIDENCE_KEY, eval_capture_enabled

from .eval_span import add_eval_event, capture_active

_INVOCATION: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "replay_invocation", default=None
)
_ATTEMPT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "replay_attempt", default=None
)
_REASONING_DROPPED: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "replay_reasoning_dropped", default=None
)


_IDENTITIES: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "replay_served_identities", default=None
)

_ATTEMPT_CLAIMED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "replay_attempt_claimed", default=False
)
_WIRE_CALL: contextvars.ContextVar[Any | None] = contextvars.ContextVar(
    "replay_wire_call", default=None
)
_STRUCTURED_WIRE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "replay_structured_wire", default=None
)


@contextmanager
def served_identities() -> Iterator[list[dict[str, Any]]]:
    identities: list[dict[str, Any]] = []
    token = _IDENTITIES.set(identities)
    try:
        yield identities
    finally:
        _IDENTITIES.reset(token)


@contextmanager
def structured_wire_slot() -> Iterator[dict[str, Any]]:
    """One structured call's wire response, scoped to that call alone."""
    slot: dict[str, Any] = {}
    token = _STRUCTURED_WIRE.set(slot)
    try:
        yield slot
    finally:
        _STRUCTURED_WIRE.reset(token)


def note_wire_response(data: dict[str, Any]) -> None:
    if (slot := _STRUCTURED_WIRE.get()) is not None:
        slot["response"] = data


@contextmanager
def model_attempt() -> Iterator[dict[str, str]]:
    """A model call's logical identity, distinct from the call that contains it."""
    if (attempt := _ATTEMPT.get()) is not None and (invocation := _INVOCATION.get()):
        if not _ATTEMPT_CLAIMED.get():
            _ATTEMPT_CLAIMED.set(True)
            yield {
                "invocation_id": invocation,
                "attempt_id": attempt,
                "call_id": attempt.rsplit(":", 1)[0],
            }
            return
        call_id = f"{invocation}:nested-{uuid.uuid4().hex[:12]}"
        attempt = f"{call_id}:1"
        attempt_token = _ATTEMPT.set(attempt)
        claimed_token = _ATTEMPT_CLAIMED.set(True)
        try:
            yield {"invocation_id": invocation, "attempt_id": attempt, "call_id": call_id}
        finally:
            _ATTEMPT_CLAIMED.reset(claimed_token)
            _ATTEMPT.reset(attempt_token)
        return
    invocation = uuid.uuid4().hex
    attempt = f"{invocation}:0:1"
    invocation_token = _INVOCATION.set(invocation)
    attempt_token = _ATTEMPT.set(attempt)
    claimed_token = _ATTEMPT_CLAIMED.set(True)
    try:
        yield {
            "invocation_id": invocation,
            "attempt_id": attempt,
            "call_id": f"{invocation}:0",
        }
    finally:
        _ATTEMPT_CLAIMED.reset(claimed_token)
        _ATTEMPT.reset(attempt_token)
        _INVOCATION.reset(invocation_token)


def current_invocation() -> str | None:
    return _INVOCATION.get()


def current_attempt() -> str | None:
    return _ATTEMPT.get()


def reasoning_dropped() -> int:
    return _REASONING_DROPPED.get() or 0


def _native(kind: str, **payload: Any) -> None:
    add_eval_event(kind, {
        "invocation_id": _INVOCATION.get(),
        "attempt_id": _ATTEMPT.get(),
        **payload,
    })


def _transport_record(kind: str, attempt: _WireAttempt, **payload: Any) -> None:
    data = {
        "invocation_id": attempt.invocation_id,
        "attempt_id": attempt.attempt_id,
        "transport_attempt_id": attempt.transport_attempt_id,
        "response_id": attempt.response_id,
        **payload,
    }
    record(kind, **data)
    _native(kind, **data)


def record(kind: str, **payload: Any) -> None:
    sink = context.get_value(EVAL_EVIDENCE_KEY)
    if callable(sink):
        if kind == "transport_response":
            span = trace.get_current_span()
            headers = payload.get("headers", {})
            if headers.get("x-omniroute-model"):
                span.set_attribute("nora.model.served", headers["x-omniroute-model"])
            if headers.get("x-omniroute-provider"):
                span.set_attribute("nora.model.provider", headers["x-omniroute-provider"])
        identity = {"invocation_id": _INVOCATION.get(), "attempt_id": _ATTEMPT.get(), **payload}
        sink(kind, **identity)


def _argument_validation_failure(error: BaseException | None) -> bool:
    """Recognize the SDK's pre-callback validation, never a handler failure."""
    if not isinstance(error, ValueError) or not isinstance(error.__cause__, ValidationError):
        return False
    frames = []
    tb = error.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_code)
        tb = tb.tb_next
    # ponytail: pinned SDK boundary; an SDK path change stays unknown until re-proved.
    return frames[-2:] == [DecoratedFunctionTool.stream.__code__,
                           FunctionToolMetadata.validate_input.__code__]


class ReplayHooks(HookProvider):
    def __init__(self) -> None:
        self.invocation = uuid.uuid4().hex
        self.call = 0
        self.attempt = 0
        self.parent: str | None = None
        self.parent_attempt: str | None = None
        self.parent_claimed = False
        self.cancelled_attempts: set[str] = set()

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        for event in (
            BeforeInvocationEvent,
            AfterInvocationEvent,
            BeforeModelCallEvent,
            BeforeToolCallEvent,
            AfterToolCallEvent,
        ):
            registry.add_callback(event, self.capture)
        registry.add_callback(
            AfterModelCallEvent, self.capture, order=HookOrder.SDK_LAST
        )

    def capture(self, event: Any) -> None:
        if isinstance(event, BeforeInvocationEvent):
            self.parent = _INVOCATION.get()
            self.parent_attempt = _ATTEMPT.get()
            self.parent_claimed = _ATTEMPT_CLAIMED.get()
            self.invocation = uuid.uuid4().hex
            self.call = self.attempt = 0
        _INVOCATION.set(self.invocation)
        if isinstance(event, BeforeInvocationEvent):
            _ATTEMPT.set(None)
            _ATTEMPT_CLAIMED.set(False)
            record("invocation_started", parent_invocation_id=self.parent)
        elif isinstance(event, BeforeModelCallEvent):
            self.attempt += 1
            _ATTEMPT.set(f"{self.invocation}:{self.call}:{self.attempt}")
            _ATTEMPT_CLAIMED.set(False)
            if event.cancel:
                self.cancelled_attempts.add(_ATTEMPT.get() or "")
            record("call_started", call_id=f"{self.invocation}:{self.call}", cancelled=event.cancel)
            if event.cancel:
                record("call_cancelled", reason=event.cancel)
                return
            from .reasoning_strip import dropped_reasoning_blocks
            dropped = dropped_reasoning_blocks(event.agent.model, event.agent.messages)
            _REASONING_DROPPED.set(dropped)
            record("reasoning_carry", dropped_blocks=dropped)
        elif isinstance(event, AfterModelCallEvent):
            record(
                "call_finished",
                call_id=f"{self.invocation}:{self.call}",
                retry=event.retry,
                error_type=type(event.exception).__name__ if event.exception else None,
                cancelled=(
                    (event.stop_response is not None
                     and event.stop_response.stop_reason == "cancelled")
                    or (_ATTEMPT.get() in self.cancelled_attempts)
                ),
            )
            self.cancelled_attempts.discard(_ATTEMPT.get() or "")
            if not event.retry:
                self.call += 1
                self.attempt = 0
        elif isinstance(event, BeforeToolCallEvent):
            record("tool_started", tool=event.tool_use, cancelled=event.cancel_tool)
        elif isinstance(event, AfterToolCallEvent):
            record(
                "tool_finished",
                tool=event.tool_use,
                result=event.result,
                retry=event.retry,
                error_type=type(event.exception).__name__ if event.exception else None,
                **({"argument_validation": "rejected_before_dispatch"}
                   if _argument_validation_failure(event.exception) else {}),
            )
        elif isinstance(event, AfterInvocationEvent):
            record(
                "invocation_finished",
                outcome=str(getattr(event.result, "stop_reason", "unavailable")),
            )
            _INVOCATION.set(self.parent)
            _ATTEMPT.set(self.parent_attempt)
            _ATTEMPT_CLAIMED.set(self.parent_claimed)


def hooks() -> list[HookProvider | HookCallback[Any]]:
    return [ReplayHooks()] if eval_capture_enabled() else []


class _WireAttempt:
    def __init__(self, call: _WireCall) -> None:
        logical_attempt = _ATTEMPT.get() or "unattributed"
        self.invocation_id = _INVOCATION.get()
        self.attempt_id = logical_attempt
        self.transport_attempt_id = f"{logical_attempt}:http:{len(call.attempts) + 1}"
        self.response_id = uuid.uuid4().hex
        self.started = time.time_ns()
        self.finished = False


class _WireCall:
    def __init__(self, *, method: str, role: str | None) -> None:
        self.method = method
        self.role = role
        self.attempts: list[_WireAttempt] = []

    def begin(self, request: Any) -> _WireAttempt:
        attempt = _WireAttempt(self)
        self.attempts.append(attempt)
        try:
            body = request.content
        except (AttributeError, RuntimeError):
            body = b""
        from .telemetry import record_eval_model_wire
        record_eval_model_wire(body, transport_attempt_id=attempt.transport_attempt_id)
        _transport_record("transport_started", attempt)
        return attempt

    def finish(self, attempt: _WireAttempt, **payload: Any) -> None:
        if attempt.finished:
            return
        attempt.finished = True
        _transport_record(
            "transport_finished", attempt,
            latency_ns=time.time_ns() - attempt.started, **payload)

    def latest(self) -> _WireAttempt | None:
        return self.attempts[-1] if self.attempts else None

    def open(self) -> _WireAttempt | None:
        for attempt in reversed(self.attempts):
            if not attempt.finished:
                return attempt
        return None


def _http_error_type(status_code: int) -> str:
    return {
        400: "BadRequestError", 401: "AuthenticationError", 403: "PermissionDeniedError",
        404: "NotFoundError", 409: "ConflictError", 422: "UnprocessableEntityError",
        429: "RateLimitError",
    }.get(status_code, "InternalServerError" if status_code >= 500 else "APIStatusError")


def _transport_error_type(exc: BaseException) -> str:
    from openai._base_client import request_exceptions, timeout_exceptions
    if isinstance(exc, timeout_exceptions()):
        return "APITimeoutError"
    if isinstance(exc, request_exceptions()):
        return "APIConnectionError"
    return type(exc).__name__


async def _send_observed(delegate: Any, request: Any, **kwargs: Any) -> Any:
    state = _WIRE_CALL.get()
    if state is None:
        return await delegate(request, **kwargs)
    attempt = state.begin(request)
    try:
        response = await delegate(request, **kwargs)
    except BaseException as exc:
        state.finish(
            attempt, error_type=_transport_error_type(exc),
            reasoning_availability="capture_unavailable")
        raise
    if response.status_code >= 400:
        state.finish(
            attempt, error_type=_http_error_type(response.status_code),
            reasoning_availability="capture_unavailable")
    return response


def _install_send_capture(client: Any) -> None:
    delegate = getattr(client, "_send_request", None)
    if delegate is None or getattr(delegate, "_nora_wire_capture", False):
        return

    async def observed(request: Any, **kwargs: Any) -> Any:
        return await _send_observed(delegate, request, **kwargs)

    observed._nora_wire_capture = True  # type: ignore[attr-defined]
    client._send_request = observed


class _ResponseAssembly:
    """Assemble the wire response choices a reader consumes, across stream deltas."""

    def __init__(self, *, response_id: str, transport_attempt_id: str, method: str,
                 stream: bool) -> None:
        self.response_id = response_id
        self.transport_attempt_id = transport_attempt_id
        self.method = method
        self.stream = stream
        self.choices: dict[int, dict[str, Any]] = {}
        self.usage: dict[str, Any] = {}

    @staticmethod
    def _append_text(current: str, value: Any) -> str:
        if value is None:
            return current
        if isinstance(value, str):
            return current + value
        return current + json.dumps(value, ensure_ascii=False)

    def add(self, data: dict[str, Any]) -> None:
        if isinstance(data.get("usage"), dict):
            self.usage = data["usage"]
        for choice in data.get("choices") or []:
            index = int(choice.get("index") or 0)
            assembled = self.choices.setdefault(index, {
                "index": index,
                "role": "",
                "content": "",
                "reasoning_content": "",
                "reasoning": "",
                "tool_calls": {},
                "finish_reason": "",
            })
            part = choice.get("delta") or choice.get("message") or {}
            if part.get("role"):
                assembled["role"] = part["role"]
            assembled["content"] = self._append_text(assembled["content"], part.get("content"))
            for key in ("reasoning_content", "reasoning"):
                assembled[key] = self._append_text(assembled[key], part.get(key))
            for position, call in enumerate(part.get("tool_calls") or []):
                tool_index = int(call.get("index") if call.get("index") is not None else position)
                tool = assembled["tool_calls"].setdefault(tool_index, {
                    "index": tool_index, "id": "",
                    "function": {"name": "", "arguments": ""},
                })
                if call.get("id"):
                    tool["id"] += call["id"]
                function = call.get("function") or {}
                if function.get("name"):
                    tool["function"]["name"] += function["name"]
                if function.get("arguments"):
                    tool["function"]["arguments"] += function["arguments"]
            if choice.get("finish_reason"):
                assembled["finish_reason"] = choice["finish_reason"]

    def events(self) -> list[dict[str, Any]]:
        return [{
            "invocation_id": _INVOCATION.get(),
            "attempt_id": _ATTEMPT.get(),
            "transport_attempt_id": self.transport_attempt_id,
            "response_id": self.response_id,
            "wire_method": self.method,
            "stream": self.stream,
            "index": assembled["index"],
            "role": assembled["role"],
            "content": assembled["content"],
            "reasoning_content": assembled["reasoning_content"],
            "reasoning": assembled["reasoning"],
            "tool_calls": [
                assembled["tool_calls"][index] for index in sorted(assembled["tool_calls"])
            ],
            "finish_reason": assembled["finish_reason"],
            "wire_finish_reason": assembled["finish_reason"],
        } for _, assembled in sorted(self.choices.items())]


def _emit_response_choices(assembly: _ResponseAssembly) -> None:
    for choice in assembly.events():
        add_eval_event("model_response_choice", choice)


def _wire_span_messages(request: dict[str, Any]) -> list[Message]:
    messages: list[Message] = []
    for message in request.get("messages") or []:
        content = message.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict))
        messages.append(cast(Message, {
            "role": message.get("role", "user"),
            "content": [{"text": content}],
        }))
    return messages


def _open_owned_span(request: dict[str, Any]) -> Any | None:
    if not capture_active():
        return None
    current = trace.get_current_span()
    if (getattr(current, "attributes", {}) or {}).get("gen_ai.operation.name") == "chat":
        return None
    from .telemetry import start_raw_model_span
    system = next((m.get("content") for m in request.get("messages") or []
                   if m.get("role") == "system"), None)
    messages = [m for m in _wire_span_messages(request) if m.get("role") != "system"]
    return start_raw_model_span(
        messages=messages, model_id=str(request.get("model", "")), system_prompt=system)


def _close_owned_span(span: Any, assembly: _ResponseAssembly, started: int) -> None:
    if span is None:
        return
    from .telemetry import end_raw_model_span
    first = assembly.events()[0] if assembly.choices else {}
    end_raw_model_span(
        span=span, content=first.get("content", ""),
        finish_reason=first.get("finish_reason", ""),
        input_tokens=assembly.usage.get("prompt_tokens"),
        output_tokens=assembly.usage.get("completion_tokens"),
        total_tokens=assembly.usage.get("total_tokens"),
        latency_seconds=(time.time_ns() - started) / 1_000_000_000)


def _close_owned_span_error(span: Any, exc: BaseException) -> None:
    if span is None:
        return
    from .telemetry import end_raw_model_span_with_error
    end_raw_model_span_with_error(
        span=span, error_message=str(exc) or type(exc).__name__,
        exception=exc if isinstance(exc, Exception) else None)


class _Completions:
    def __init__(self, completions: Any, role: str | None = None) -> None:
        self.completions = completions
        self.role = role

    async def create(self, **request: Any) -> Any:
        return await self._request("create", request)

    async def parse(self, **request: Any) -> Any:
        return await self._request("parse", request)

    async def _request(self, method: str, request: dict[str, Any]) -> Any:
        started = time.time_ns()
        stream = bool(request.get("stream"))
        wire = _WireCall(method=method, role=self.role)
        wire_token = _WIRE_CALL.set(wire)
        owned_span = _open_owned_span(request)
        owned_open = owned_span is not None
        try:
            with (trace.use_span(owned_span, end_on_exit=False)
                  if owned_span is not None else nullcontext()):
                raw = await getattr(self.completions.with_raw_response, method)(**request)
                response = raw.parse()
                attempt = wire.latest()
                if attempt is None:
                    raise RuntimeError("wire capture unavailable")
                headers = {
                    key: raw.headers.get(key)
                    for key in ("x-omniroute-model", "x-omniroute-provider")
                }
                identities = _IDENTITIES.get()
                if identities is not None:
                    identities.append(headers)
                assembly = _ResponseAssembly(
                    response_id=attempt.response_id,
                    transport_attempt_id=attempt.transport_attempt_id,
                    method=method, stream=stream)
                if not stream:
                    latency_ns = time.time_ns() - attempt.started
                    _transport_record(
                        "transport_response", attempt,
                        response=response,
                        **({"model_role": self.role} if self.role else {}),
                        headers=headers,
                        identity_availability=(
                            "observed" if all(headers.values()) else "unavailable"),
                        latency_ns=latency_ns)
                    data = response.model_dump()
                    note_wire_response(data)
                    assembly.add(data)
                    _emit_response_choices(assembly)
                    messages = [c.get("message", {}) for c in data.get("choices", [])]
                    availability = (
                        "observed"
                        if any(m.get("reasoning") or m.get("reasoning_content") for m in messages)
                        else "absent"
                    )
                    wire.finish(attempt, reasoning_availability=availability)
                    if owned_open:
                        _close_owned_span(owned_span, assembly, started)
                        owned_open = False
                    return response
                if owned_open:
                    owned_open = False  # ownership transfers to the stream wrapper
                return _Stream(response, headers, attempt.started, self.role, attempt,
                               assembly, owned_span)
        except BaseException as exc:
            if (attempt := wire.open()) is not None:
                wire.finish(
                    attempt, error_type=type(exc).__name__,
                    reasoning_availability="capture_unavailable")
            if owned_open:
                _close_owned_span_error(owned_span, exc)
            raise
        finally:
            _WIRE_CALL.reset(wire_token)


class _Stream:
    def __init__(self, stream: Any, headers: dict[str, Any], started: int,
                 role: str | None, wire_attempt: _WireAttempt,
                 assembly: _ResponseAssembly, owned_span: Any | None = None) -> None:
        self.stream, self.headers, self.started = stream, headers, started
        self.reasoning = "absent"
        self.role = role
        self.wire_attempt = wire_attempt
        self.assembly = assembly
        self.owned_span = owned_span
        self.finished = False

    def __aiter__(self) -> _Stream:
        return self

    def _finish(self, **extra: Any) -> None:
        if self.finished:
            return
        self.finished = True
        _emit_response_choices(self.assembly)
        wire = _WIRE_CALL.get()
        if wire is not None:
            wire.finish(self.wire_attempt, reasoning_availability=self.reasoning, **extra)
        else:
            _transport_record(
                "transport_finished", self.wire_attempt,
                reasoning_availability=self.reasoning,
                latency_ns=time.time_ns() - self.wire_attempt.started, **extra)
        if self.owned_span is not None:
            if extra.get("error_type"):
                error = RuntimeError(str(extra["error_type"]))
                _close_owned_span_error(self.owned_span, error)
            else:
                _close_owned_span(self.owned_span, self.assembly, self.wire_attempt.started)
            self.owned_span = None

    async def __anext__(self) -> Any:
        try:
            chunk = await self.stream.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except BaseException as exc:
            self.reasoning = "capture_unavailable"
            self._finish(error_type=type(exc).__name__)
            raise
        data = chunk.model_dump()
        self.assembly.add(data)
        for choice in data.get("choices", []):
            delta = choice.get("delta") or {}
            if delta.get("reasoning") or delta.get("reasoning_content"):
                self.reasoning = "observed"
            elif delta.get("redacted_reasoning"):
                self.reasoning = "redacted"
        latency_ns = time.time_ns() - self.wire_attempt.started
        _transport_record(
            "transport_response", self.wire_attempt,
            response=chunk,
            **({"model_role": self.role} if self.role else {}),
            headers=self.headers,
            identity_availability="observed" if all(self.headers.values()) else "unavailable",
            latency_ns=latency_ns)
        return chunk

@asynccontextmanager
async def client_capture(client: Any, *, role: str | None = None) -> AsyncIterator[Any]:
    if not eval_capture_enabled() and _IDENTITIES.get() is None:
        yield client
    else:
        _install_send_capture(client)
        with model_attempt():
            yield SimpleNamespace(
                chat=SimpleNamespace(completions=_Completions(client.chat.completions, role)),
                beta=SimpleNamespace(chat=SimpleNamespace(
                    completions=_Completions(client.beta.chat.completions, role))),
            )
