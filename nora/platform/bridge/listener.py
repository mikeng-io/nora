"""Shared reconnecting SSE listener mechanics for bridge-backed platforms."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp


class BridgeListener:
    def __init__(
        self,
        base_url: str,
        *,
        platform: str,
        connection_name: str,
        path: str,
        headers: Callable[[], dict[str, str]],
        max_backoff: float = 60.0,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}{path}"
        self._platform = platform
        self._connection_name = connection_name
        self._headers = headers
        self._max_backoff = max_backoff
        self._sleep = sleeper
        self._clock = clock
        self.last_event_at: float | None = None
        self.connected = False

    def _next_backoff(self, attempt: int) -> float:
        """Full jitter: uniform(0, min(cap, base * 2**attempt))."""
        return random.uniform(0.0, min(self._max_backoff, 1.0 * (2**attempt)))  # noqa: S311

    async def listen(self, on_event: Callable[[dict], Awaitable[None]]) -> None:
        attempt = 0
        while True:
            try:
                await self._stream(on_event)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — reconnect, always
                self._log().warning(
                    "SSE connection failed (%s); reconnecting", type(exc).__name__
                )
            finally:
                self.connected = False
            delay = self._next_backoff(attempt)
            attempt = min(attempt + 1, 6)
            self._log().info("reconnecting to %s in %.1fs", self._connection_name, delay)
            await self._sleep(delay)

    async def _stream(self, on_event: Callable[[dict], Awaitable[None]]) -> None:
        timeout = aiohttp.ClientTimeout(total=None, sock_read=None)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(self._url, headers=self._headers()) as resp,
        ):
            resp.raise_for_status()
            self.connected = True
            self._log().info("SSE connected to %s", self._url)
            async for raw in resp.content:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith(":"):
                    self._on_comment()
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    self._log().warning("skipping unparseable SSE line")
                    continue
                self.last_event_at = self._clock()
                await self._dispatch(event, on_event)

    def _on_comment(self) -> None:
        pass

    async def _dispatch(
        self, event: Any, on_event: Callable[[dict], Awaitable[None]],
    ) -> None:
        try:
            await on_event(event)
        except Exception:  # noqa: BLE001 — one event cannot kill the stream
            self._log().exception("event handler raised; continuing")

    def _log(self) -> logging.Logger:
        return logging.getLogger(f"nora.{self._platform}.listener")
