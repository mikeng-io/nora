"""SSE client for the instagram-bridge (`GET /events`)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ...infra.service_auth import service_auth_headers
from ..bridge.listener import BridgeListener
from .self_id import AUTHENTICATED


class InstagramListener(BridgeListener):
    def __init__(
        self,
        base_url: str,
        *,
        max_backoff: float = 60.0,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            base_url, platform="instagram", connection_name="instagram-bridge",
            path="/events",
            headers=lambda: {
                **service_auth_headers(), "Accept": "text/event-stream",
            },
            max_backoff=max_backoff, sleeper=sleeper, clock=clock,
        )
        self.session_state: str | None = None

    @property
    def session_degraded(self) -> bool:
        return self.session_state is not None and self.session_state != AUTHENTICATED

    async def _dispatch(
        self, event: Any, on_event: Callable[[dict], Awaitable[None]],
    ) -> None:
        kind = event.get("kind") if isinstance(event, dict) else None
        if kind == "heartbeat":
            self._absorb_heartbeat(event)
            return
        if kind == "dropped":
            self._log().warning(
                "bridge dropped inbound events while no SSE client was "
                "connected (dropped_total=%s) — audit rows were lost upstream",
                event.get("dropped_total"),
            )
            return
        await super()._dispatch(event, on_event)

    def _absorb_heartbeat(self, event: dict) -> None:
        """Record session state, logging only transitions."""
        state = event.get("session")
        state = state if isinstance(state, str) and state else None
        if state == self.session_state:
            return
        previous, self.session_state = self.session_state, state
        if state is None:
            return
        log = logging.getLogger("nora.instagram.listener")
        if state != AUTHENTICATED:
            log.error(
                "instagram session is now %r (was %r) — sends will be refused until a "
                "human clears it; Nora is DEGRADED on instagram, not merely quiet",
                state, previous,
            )
        elif previous is not None:
            log.info("instagram session recovered: %r -> %r", previous, state)
