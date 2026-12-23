"""Hears in a chat-completions stream which tool a model has begun to call. Strands names it only
once the call is whole. Nothing passes through changed: the chunks, their order and the request
are the client's own."""

from __future__ import annotations

import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

log = logging.getLogger("nora.agent.tool_begun")


class _HeardStream:
    """`stream`, read on from wherever it stands, as the client's own is."""

    def __init__(self, stream: Any, heard: Callable[[str], None]) -> None:
        self._stream, self._heard = stream, heard
        self._begun: set[int] = set()
        self._listens = True

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def __aiter__(self) -> _HeardStream:
        return self

    async def __anext__(self) -> Any:
        chunk = await self._stream.__anext__()
        if self._listens:
            try:
                self._listen(chunk)
            except Exception as exc:  # noqa: BLE001 — hearing is never worth the answer
                self._listens = False
                log.warning("a tool call's beginning was not heard: %s", type(exc).__name__)
        return chunk

    def _listen(self, chunk: Any) -> None:
        for choice in (chunk.choices or ())[:1]:
            for call in choice.delta.tool_calls or ():
                if call.index not in self._begun and call.function and call.function.name:
                    self._begun.add(call.index)
                    self._heard(call.function.name)


class HeardClient:
    """`client`, whose streamed completions tell `heard` each tool's name as its call begins. The
    client itself is shared by every turn and is not touched."""

    def __init__(self, client: Any, heard: Callable[[str], None]) -> None:
        self._client, self._heard = client, heard
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def _create(self, **request: Any) -> Any:
        response = await self._client.chat.completions.create(**request)
        return _HeardStream(response, self._heard) if request.get("stream") else response
