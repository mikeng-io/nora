"""SSE client for signal-cli."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from ..bridge.listener import BridgeListener


class SignalListener(BridgeListener):
    def __init__(
        self,
        base_url: str,
        *,
        max_backoff: float = 60.0,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            base_url, platform="signal", connection_name="signal-cli",
            path="/api/v1/events", headers=lambda: {"Accept": "text/event-stream"},
            max_backoff=max_backoff, sleeper=sleeper, clock=clock,
        )

    def _on_comment(self) -> None:
        # signal-cli's keep-alive is the only evidence a quiet room's socket is alive.
        self.last_event_at = self._clock()
