"""Hears in a chat-completions answer what Strands tells nobody, or only once it is whole: which
model answers, and which tool it has begun to call. Nothing passes through changed: the chunks,
their order and the request are the client's own."""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from opentelemetry import trace

from .usage_spans import name_served

log = logging.getLogger("nora.agent.tool_begun")


class _ToolCalls:
    """Tells each tool's name once, as its call begins."""

    def __init__(self, heard: Callable[[str], None]) -> None:
        self._heard = heard
        self._begun: set[int] = set()

    def __call__(self, chunk: Any) -> None:
        for choice in (chunk.choices or ())[:1]:
            for call in choice.delta.tool_calls or ():
                if call.index not in self._begun and call.function and call.function.name:
                    self._begun.add(call.index)
                    self._heard(call.function.name)


class _HeardStream:
    """`stream`, read on from wherever it stands, as the client's own is."""

    def __init__(self, stream: Any, listeners: dict[str, Callable[[Any], None]]) -> None:
        self._stream, self._listeners = stream, listeners

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def __aiter__(self) -> _HeardStream:
        return self

    async def __anext__(self) -> Any:
        chunk = await self._stream.__anext__()
        for what, listen in tuple(self._listeners.items()):
            try:
                listen(chunk)
            except Exception as exc:  # noqa: BLE001 — hearing is never worth the answer
                del self._listeners[what]
                log.warning("%s was not heard: %s", what, type(exc).__name__)
        return chunk


class HeardClient:
    """`client`, whose streamed completions name the model that answers to the call under way, and
    tell `begun`, where there is one, each tool's name as its call begins. The client itself is
    shared by every turn and is not touched."""

    def __init__(self, client: Any, begun: Callable[[str], None] | None) -> None:
        self._client, self._begun = client, begun
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def _create(self, **request: Any) -> Any:
        response = await self._client.chat.completions.create(**request)
        span = trace.get_current_span()
        if not request.get("stream"):
            name_served(span, getattr(response, "model", None))
            return response
        listeners: dict[str, Callable[[Any], None]] = {
            "the model that answers": lambda chunk: name_served(
                span, chunk.model if _carries(chunk) else None)}
        if self._begun is not None:
            listeners["a tool call's beginning"] = _ToolCalls(self._begun)
        return _HeardStream(response, listeners)


def _carries(chunk: Any) -> bool:
    """Whether a chunk holds part of an answer, and does not only keep the line open."""
    if getattr(chunk, "usage", None):
        return True
    for choice in getattr(chunk, "choices", None) or ():
        delta = getattr(choice, "delta", None)
        said = {**getattr(delta, "__dict__", {}), **(getattr(delta, "model_extra", None) or {})}
        if getattr(choice, "finish_reason", None) or any(
                value for name, value in said.items() if name != "role"):
            return True
    return False
