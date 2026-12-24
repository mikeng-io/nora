"""The publisher's reading of the managed grants: whether it answered, and when to ask again."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nora.config_reload import POLL_SECONDS
from nora.domain.admitted_senders import AdmittedSenders, SendersUnreadableError

log = logging.getLogger("nora.bridge.projection")

#: Past this the managed grants count as unreadable, so a hanging store leaves no old list standing.
_ANSWER_SECONDS = 5.0
#: A grant store that restarts is back within a second or two; a whole tick would cost more
#: messages than the restart does.
_RETRY_SECONDS = 0.25
_RETRY_FOR_SECONDS = 5.0

#: Reads the managed grants for one platform: the loaded config, the live policy, the platform.
ReadSenders = Callable[[Any, Any, str], Awaitable[AdmittedSenders]]


class ManagedGrants:
    """One platform's reader. Until a read has answered, nobody can say who is admitted."""

    def __init__(self, platform: str, read: ReadSenders | None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._platform, self._read, self._clock = platform, read, clock
        self._failing_since: float | None = None
        self.answered = False

    @property
    def failing(self) -> bool:
        return self._failing_since is not None

    async def senders(self, cfg: Any, policy: Any) -> AdmittedSenders | None:
        """Whom the grants admit, or None when they cannot be read now."""
        try:
            if self._read is None:
                raise SendersUnreadableError("no-reader")
            async with asyncio.timeout(_ANSWER_SECONDS):
                senders = await self._read(cfg, policy, self._platform)
        except Exception as exc:  # noqa: BLE001 — whatever it is, nobody may be admitted by it
            if self._failing_since is None:
                log.error("%s: the managed grants cannot be read (%s); nobody is admitted",
                          self._platform, type(exc).__name__)
                self._failing_since = self._clock()
            self.answered = False
            return None
        self._failing_since, self.answered = None, True
        return senders

    def pause(self) -> float:
        """How long to wait before the next tick."""
        since = self._failing_since
        soon = since is not None and self._clock() - since < _RETRY_FOR_SECONDS
        return _RETRY_SECONDS if soon else POLL_SECONDS
