"""One browser, one session: signing in ends the session the browser held until then, whoever it
belonged to (docs/design/web/sign-in.md, «The session»). Its device goes with it. A person's
sessions in other browsers are not touched."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable, Callable

from nora.domain.managed import OutcomeStatus
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.replaced_sessions")

#: How long a sign-in waits for the end of the older session.
_PATIENCE_SECONDS = 3.0
#: When it is tried again after that, in seconds from the try before.
_PAUSES = (5.0, 30.0, 120.0, 600.0, 3600.0)
#: How many of them wait for another try at most; each belongs to a sign-in that succeeded.
_MOST_WAITING = 200


class ReplacedSessions:
    """Ends older sessions by the token their browser still held. No token is logged or stored."""

    def __init__(
        self, sessions: SessionAuthority, *, pauses: tuple[float, ...] = _PAUSES,
        patience_seconds: float = _PATIENCE_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._sessions, self._pauses, self._sleep = sessions, pauses, sleep
        self._patience = patience_seconds
        self._later: set[asyncio.Task[None]] = set()
        self._closed = False

    async def end(self, token: str) -> None:
        """End the session of `token`. Never raises: a new sign-in stands whatever becomes of the
        old session, and one that cannot be ended now is tried again beside it."""
        try:
            async with asyncio.timeout(self._patience):
                if await self._ended(token):
                    return
        except TimeoutError:
            log.warning("replaced session not ended yet: no answer in time")
        if self._closed:
            return
        if len(self._later) >= _MOST_WAITING:
            log.error("a replaced session stays: too many wait to be ended")
            return
        task = asyncio.create_task(self._try_again(token), context=contextvars.Context())
        self._later.add(task)
        task.add_done_callback(self._later.discard)

    async def _try_again(self, token: str) -> None:
        for pause in self._pauses:
            await self._sleep(pause)
            if await self._ended(token):
                return
        log.error("a replaced session was not ended and stays until it lapses")

    async def _ended(self, token: str) -> bool:
        """Whether it is over: ended now, or none before."""
        try:
            read, held = await self._sessions.whoami(token)
            if read.status is OutcomeStatus.DENIED:
                return True
            if read.status is not OutcomeStatus.COMPLETE or held is None:
                return False
            if held.external_id is None:
                log.error("a replaced session names no holder and stays until it lapses")
                return True
            done = await self._sessions.end_session(
                external_id=held.external_id, session_id=held.session_id)
            if done.status is not OutcomeStatus.COMPLETE:
                return False
            log.info("a browser signed in again and its older session was ended")
            return True
        except Exception as exc:  # noqa: BLE001 — its text may quote what was sent
            log.warning("replaced session not ended yet: error=%s", type(exc).__name__)
            return False

    async def close(self) -> None:
        """Let go of what waits for another try; those sessions lapse by themselves."""
        self._closed = True
        waiting = tuple(self._later)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
