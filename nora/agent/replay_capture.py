"""Private replay lifecycle and transport capture. Inert outside eval capture."""

from __future__ import annotations

import contextvars
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any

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

_LAST_WIRE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "replay_last_wire", default=None
)


@contextmanager
def served_identities() -> Iterator[list[dict[str, Any]]]:
    identities: list[dict[str, Any]] = []
    token = _IDENTITIES.set(identities)
    try:
        yield identities
    finally:
        _IDENTITIES.reset(token)


def current_wire_response() -> dict[str, Any] | None:
    return _LAST_WIRE.get()


@contextmanager
def model_attempt() -> Iterator[dict[str, str]]:
    """A standalone model call's logical identity when no agent invocation owns it."""
    if (attempt := _ATTEMPT.get()) is not None and (invocation := _INVOCATION.get()):
        yield {
            "invocation_id": invocation,
            "attempt_id": attempt,
            "call_id": attempt.rsplit(":", 1)[0],
        }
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


def _native(kind: str, **payload: Any) -> None:
    add_eval_event(kind, {
        "invocation_id": _INVOCATION.get(),
        "attempt_id": _ATTEMPT.get(),
        **payload,
    })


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
        sink(kind, invocation_id=_INVOCATION.get(), attempt_id=_ATTEMPT.get(), **payload)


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
            self.invocation = uuid.uuid4().hex
            self.call = self.attempt = 0
        _INVOCATION.set(self.invocation)
        if isinstance(event, BeforeInvocationEvent):
            _ATTEMPT.set(None)
            record("invocation_started", parent_invocation_id=self.parent)
        elif isinstance(event, BeforeModelCallEvent):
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


def hooks() -> list[HookProvider | HookCallback[Any]]:
    return [ReplayHooks()] if eval_capture_enabled() else []


class _ResponseAssembly:
    """Assemble the wire response choices a reader consumes, across stream deltas."""

    def __init__(self, *, response_id: str, method: str, stream: bool) -> None:
        self.response_id = response_id
        self.method = method
        self.stream = stream
        self.choices: dict[int, dict[str, Any]] = {}

    @staticmethod
    def _append_text(current: str, value: Any) -> str:
        if value is None:
            return current
        if isinstance(value, str):
            return current + value
        return current + json.dumps(value, ensure_ascii=False)

    def add(self, data: dict[str, Any]) -> None:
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
        response_id = uuid.uuid4().hex
        stream = bool(request.get("stream"))
        from .telemetry import record_eval_model_request
        record_eval_model_request(request)
        record("transport_started", response_id=response_id)
        _native("transport_started", response_id=response_id)
        try:
            raw = await getattr(self.completions.with_raw_response, method)(**request)
            response = raw.parse()
            headers = {
                key: raw.headers.get(key) for key in ("x-omniroute-model", "x-omniroute-provider")
            }
            identities = _IDENTITIES.get()
            if identities is not None:
                identities.append(headers)
            assembly = _ResponseAssembly(response_id=response_id, method=method, stream=stream)
            if not stream:
                latency_ns = time.time_ns() - started
                record(
                    "transport_response",
                    response=response,
                    response_id=response_id,
                    **({"model_role": self.role} if self.role else {}),
                    headers=headers,
                    identity_availability="observed" if all(headers.values()) else "unavailable",
                    latency_ns=latency_ns,
                )
                _native(
                    "transport_response",
                    response=response,
                    response_id=response_id,
                    **({"model_role": self.role} if self.role else {}),
                    headers=headers,
                    identity_availability="observed" if all(headers.values()) else "unavailable",
                    latency_ns=latency_ns,
                )
                data = response.model_dump()
                _LAST_WIRE.set(data)
                assembly.add(data)
                _emit_response_choices(assembly)
                messages = [c.get("message", {}) for c in data.get("choices", [])]
                availability = (
                    "observed"
                    if any(m.get("reasoning") or m.get("reasoning_content") for m in messages)
                    else "absent"
                )
                finished_latency_ns = time.time_ns() - started
                record("transport_finished", response_id=response_id,
                       reasoning_availability=availability,
                       latency_ns=finished_latency_ns)
                _native("transport_finished", response_id=response_id,
                        reasoning_availability=availability,
                        latency_ns=finished_latency_ns)
                return response
            return _Stream(response, headers, started, self.role, response_id, assembly)
        except BaseException as exc:
            finished_latency_ns = time.time_ns() - started
            record(
                "transport_finished",
                response_id=response_id,
                error_type=type(exc).__name__,
                reasoning_availability="capture_unavailable",
                latency_ns=finished_latency_ns,
            )
            _native(
                "transport_finished",
                response_id=response_id,
                error_type=type(exc).__name__,
                reasoning_availability="capture_unavailable",
                latency_ns=finished_latency_ns,
            )
            raise


class _Stream:
    def __init__(self, stream: Any, headers: dict[str, Any], started: int,
                 role: str | None, response_id: str,
                 assembly: _ResponseAssembly) -> None:
        self.stream, self.headers, self.started = stream, headers, started
        self.reasoning = "absent"
        self.role = role
        self.response_id = response_id
        self.assembly = assembly

    def __aiter__(self) -> _Stream:
        return self

    def _finish(self, **extra: Any) -> None:
        _emit_response_choices(self.assembly)
        latency_ns = time.time_ns() - self.started
        record("transport_finished", response_id=self.response_id,
               reasoning_availability=self.reasoning,
               latency_ns=latency_ns, **extra)
        _native("transport_finished", response_id=self.response_id,
                reasoning_availability=self.reasoning,
                latency_ns=latency_ns, **extra)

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
        latency_ns = time.time_ns() - self.started
        record(
            "transport_response",
            response=chunk,
            response_id=self.response_id,
            **({"model_role": self.role} if self.role else {}),
            headers=self.headers,
            identity_availability="observed" if all(self.headers.values()) else "unavailable",
            latency_ns=latency_ns,
        )
        _native(
            "transport_response",
            response=chunk,
            response_id=self.response_id,
            **({"model_role": self.role} if self.role else {}),
            headers=self.headers,
            identity_availability="observed" if all(self.headers.values()) else "unavailable",
            latency_ns=latency_ns,
        )
        return chunk


@asynccontextmanager
async def client_capture(client: Any, *, role: str | None = None) -> AsyncIterator[Any]:
    if not eval_capture_enabled() and _IDENTITIES.get() is None:
        yield client
    else:
        with model_attempt():
            yield SimpleNamespace(
                chat=SimpleNamespace(completions=_Completions(client.chat.completions, role)),
                beta=SimpleNamespace(chat=SimpleNamespace(
                    completions=_Completions(client.beta.chat.completions, role))),
            )
