"""SSE client for the whatsapp-bridge (`GET /events`)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ...infra.service_auth import service_auth_headers
from ..bridge.listener import BridgeListener


class WhatsAppListener(BridgeListener):
    def __init__(
        self,
        base_url: str,
        *,
        max_backoff: float = 60.0,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            base_url, platform="whatsapp", connection_name="whatsapp-bridge",
            path="/events",
            headers=lambda: {
                **service_auth_headers(), "Accept": "text/event-stream",
            },
            max_backoff=max_backoff, sleeper=sleeper, clock=clock,
        )

    async def _dispatch(
        self, event: Any, on_event: Callable[[dict], Awaitable[None]],
    ) -> None:
        event_type = event.get("type") if isinstance(event, dict) else None
        if event_type == "heartbeat":
            return
        if event_type == "dropped":
            self._log().warning(
                "bridge dropped inbound events while no SSE client was "
                "connected (dropped_total=%s) — audit rows were lost upstream",
                event.get("dropped_total"),
            )
            return
        await super()._dispatch(event, on_event)
