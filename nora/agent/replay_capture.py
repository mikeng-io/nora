"""Private replay lifecycle and transport capture. Inert outside eval capture."""

from __future__ import annotations

import asyncio
import contextvars
import json
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from openai._streaming import SSEDecoder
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

from nora.domain.run_budget import RunBudgetError
from nora.obs.tracing import EVAL_EVIDENCE_KEY, eval_capture_enabled

from .eval_span import add_eval_event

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


@contextmanager
def model_attempt() -> Iterator[dict[str, str]]:
    """A model call's logical identity, distinct from the call that contains it."""
    if (attempt := _ATTEMPT.get()) is not None and (invocation := _INVOCATION.get()):
        call_id = f"{invocation}:nested-{uuid.uuid4().hex[:12]}"
        attempt = f"{call_id}:1"
        attempt_token = _ATTEMPT.set(attempt)
        try:
            yield {"invocation_id": invocation, "attempt_id": attempt, "call_id": call_id}
        finally:
            _ATTEMPT.reset(attempt_token)
        return
    invocation = uuid.uuid4().hex
    attempt = f"{invocation}:0:1"
    invocation_token = _INVOCATION.set(invocation)
    attempt_token = _ATTEMPT.set(attempt)
    try:
        yield {
            "invocation_id": invocation,
            "attempt_id": attempt,
            "call_id": f"{invocation}:0",
        }
    finally:
        _ATTEMPT.reset(attempt_token)
        _INVOCATION.reset(invocation_token)


def current_invocation() -> str | None:
    return _INVOCATION.get()


def current_attempt() -> str | None:
    return _ATTEMPT.get()


def reasoning_dropped() -> int:
    return _REASONING_DROPPED.get() or 0


def record(kind: str, **payload: Any) -> None:
    sink = context.get_value(EVAL_EVIDENCE_KEY)
    if callable(sink):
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


def _cancelling() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


class ReplayHooks(HookProvider):
    def __init__(self) -> None:
        self.invocation = uuid.uuid4().hex
        self.call = 0
        self.attempt = 0
        self.parent: str | None = None
        self.parent_attempt: str | None = None
        self.cancelled_attempts: set[str] = set()
        self._open_call = False
        self._open_tools: dict[str, tuple[str | None, Any]] = {}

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
            self.invocation = uuid.uuid4().hex
            self.call = self.attempt = 0
            self._open_call = False
            self._open_tools.clear()
        _INVOCATION.set(self.invocation)
        if isinstance(event, BeforeInvocationEvent):
            _ATTEMPT.set(None)
            record("invocation_started", parent_invocation_id=self.parent)
        elif isinstance(event, BeforeModelCallEvent):
            self._open_call = True
            self.attempt += 1
            _ATTEMPT.set(f"{self.invocation}:{self.call}:{self.attempt}")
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
            self._open_call = False
            # A spent budget refuses follow-up dispatches inside cancelled cleanup.
            shutdown = isinstance(event.exception, RunBudgetError) and _cancelling()
            error_type = type(event.exception).__name__ if event.exception else None
            record(
                "call_finished",
                call_id=f"{self.invocation}:{self.call}",
                retry=event.retry,
                error_type=None if shutdown else error_type,
                cancelled=(
                    shutdown or (event.stop_response is not None
                     and event.stop_response.stop_reason == "cancelled")
                    or (_ATTEMPT.get() in self.cancelled_attempts)
                ),
                **({"cancel_cause": error_type} if shutdown else {}),
            )
            self.cancelled_attempts.discard(_ATTEMPT.get() or "")
            if not event.retry:
                self.call += 1
                self.attempt = 0
        elif isinstance(event, BeforeToolCallEvent):
            self._open_tools[event.tool_use["toolUseId"]] = (_ATTEMPT.get(), event.tool_use)
            record("tool_started", tool=event.tool_use, cancelled=event.cancel_tool)
        elif isinstance(event, AfterToolCallEvent):
            self._open_tools.pop(event.tool_use["toolUseId"], None)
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
            if _cancelling():
                self._close_cancelled_steps()
            record(
                "invocation_finished",
                outcome=str(getattr(event.result, "stop_reason", "unavailable")),
            )
            _INVOCATION.set(self.parent)
            _ATTEMPT.set(self.parent_attempt)

    def _close_cancelled_steps(self) -> None:
        # Task cancellation skips the SDK's per-step after-hooks.
        if self._open_call:
            record("call_finished", call_id=f"{self.invocation}:{self.call}", cancelled=True,
                   retry=False, error_type=None, cancel_cause="CancelledError")
            self.cancelled_attempts.discard(_ATTEMPT.get() or "")
            self._open_call = False
        for attempt, tool in self._open_tools.values():
            record("tool_finished", attempt_id=attempt, tool=tool, cancelled=True,
                   retry=False, error_type="CancelledError")
        self._open_tools.clear()


def hooks() -> list[HookProvider | HookCallback[Any]]:
    return [ReplayHooks()] if eval_capture_enabled() else []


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


class _ResponseAssembly:
    """Assemble the wire response choices a reader consumes, across stream deltas."""

    def __init__(self, *, method: str,
                 stream: bool) -> None:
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
            index = choice.get("index") or 0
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
                tool_index = call.get("index") if call.get("index") is not None else position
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




def record_served_headers(response: Any) -> dict[str, Any]:
    headers = {key: response.headers.get(key)
               for key in ("x-omniroute-model", "x-omniroute-provider")}
    if (identities := _IDENTITIES.get()) is not None and response.is_success:
        identities.append(headers)
    return headers


def _served_model(
    headers: dict[str, Any], payloads: list[Any], *, stream: bool,
) -> tuple[str | None, str | None]:
    """The gateway's served model: its header, else the one model a stream's chunks name.

    The gateway omits `x-omniroute-model` on streamed responses; its chunks carry
    the served `model`, beside `keepalive` chunks that name none. More than one
    named model is ambiguous and reads as unknown.
    """
    if value := headers.get("x-omniroute-model"):
        return str(value), "header"
    if not stream:
        return None, None
    named = {str(p["model"]) for p in payloads
             if isinstance(p, dict) and p.get("model") and p.get("model") != "keepalive"}
    return (named.pop(), "stream") if len(named) == 1 else (None, None)


class WireAttempt:
    """One physical dispatch, bound to its span and private recorder at dispatch."""

    def __init__(self, request: Any, body: bytes) -> None:
        from .telemetry import record_eval_model_wire

        self.owner = trace.get_current_span()
        self.context = context.get_current()
        self.slot = _STRUCTURED_WIRE.get()
        self.started = time.monotonic_ns()
        self.finished = False
        self.status: int | None = None
        self.headers: dict[str, Any] = {}
        self.stream = False
        transport_attempt_id = uuid.uuid4().hex
        self.identity = {
            "invocation_id": current_invocation(),
            "attempt_id": current_attempt(),
            "transport_attempt_id": transport_attempt_id,
            "response_id": uuid.uuid4().hex,
        }
        attrs = getattr(self.owner, "attributes", None) or {}
        self.role = request.extensions.get("nora.model.role") or attrs.get("nora.model.role")
        self.method = attrs.get("nora.model.method", "create")
        record_eval_model_wire(body, transport_attempt_id=transport_attempt_id)
        self.emit("transport_started")

    def received(self, response: Any, headers: dict[str, Any]) -> None:
        self.status = response.status_code
        self.headers = headers
        self.stream = "event-stream" in response.headers.get("content-type", "")
        for header, attribute in (("x-omniroute-model", "nora.model.served"),
                                  ("x-omniroute-provider", "nora.model.provider")):
            if value := headers.get(header):
                self.owner.set_attribute(attribute, value)

    def emit(self, kind: str, **payload: Any) -> None:
        fields = {**self.identity, **payload}
        record(kind, **fields)
        add_eval_event(kind, fields)

    def finish(self, body: bytes = b"", *, error: BaseException | None = None,
               complete: bool = True) -> None:
        if self.finished:
            return
        self.finished = True
        token = context.attach(self.context)
        try:
            self._finish(body, error, complete)
        finally:
            context.detach(token)

    def _finish(self, body: bytes, error: BaseException | None, complete: bool) -> None:
        error_type = _transport_error_type(error) if error is not None else None
        if self.status is not None and self.status >= 400:
            error_type = error_type or _http_error_type(self.status)
        assembly = _ResponseAssembly(method=self.method, stream=self.stream)
        reasoning = "absent"
        raw = body.decode("utf-8", "replace")
        payloads: list[Any] = []
        try:
            parts = (chunk.data for chunk in SSEDecoder().iter_bytes(iter((body,)))) if (
                self.stream) else (raw,)
            for part in parts:
                if self.stream and part == "[DONE]":
                    complete = True
                    break
                if part:
                    with suppress(ValueError):
                        payloads.append(json.loads(part))
        except UnicodeError:
            pass
        latency_ns = time.monotonic_ns() - self.started
        served, served_source = _served_model(self.headers, payloads, stream=self.stream)
        common = {
            "headers": self.headers,
            "served_model": served,
            "served_source": served_source,
            "identity_availability": "observed" if served else "unavailable",
            "latency_ns": latency_ns,
            "model_role": self.role,
            "status": self.status,
        }
        for payload in payloads or ([{}] if self.status is not None else []):
            data = payload if isinstance(payload, dict) else {}
            self.emit("transport_response", response=data, **common)
            if self.slot is not None and not self.stream:
                self.slot["response"] = data
            if self.stream and data.get("error"):
                error_type = error_type or "APIError"
            if isinstance(data.get("choices"), list):
                try:
                    assembly.add(data)
                except (AttributeError, TypeError, ValueError):
                    continue
                for choice in data["choices"]:
                    delta = choice.get("delta") or choice.get("message") or {}
                    if delta.get("reasoning") or delta.get("reasoning_content"):
                        reasoning = "observed"
                    elif delta.get("redacted_reasoning") and reasoning == "absent":
                        reasoning = "redacted"
        for choice in assembly.events():
            add_eval_event("model_response_choice", {**self.identity, **choice})
        self.emit("transport_finished", latency_ns=latency_ns, status=self.status,
                  body=raw, error_type=error_type,
                  reasoning_availability="capture_unavailable" if error_type or not complete
                  else reasoning)
