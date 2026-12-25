"""Whether Nora can read a network, for the status page (docs/design/web/status.md).

She asks for her own account, which every login can read. So the answer is about her login and
the ways she reads, and never moves with who is followed or when somebody posts.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from nora.domain.ports import SocialSource
from nora.domain.social_stream import Account, Failed, FailureKind, Probe

#: How often she reads her own account. In between the last answer stands.
OWN_READ_EVERY = timedelta(hours=1)
#: What stops every read of the login, whoever was asked about.
_STOPS = frozenset({FailureKind.HALT, FailureKind.BACK_OFF})

#: The poller's own way to call: counted against its hourly limit, and never two at once.
Call = Callable[[Any, int, Callable[[], Awaitable[Any]]], Awaitable[tuple[Any, int]]]


class SocialReadingHealth:
    def __init__(
        self, *, source: SocialSource, call: Call, afford: Callable[[int], bool],
        say: Callable[[str], Awaitable[None]],
    ) -> None:
        self._source = source
        self._call = call
        self._afford = afford
        self._say = say
        # None: not asked yet, or the login could not read since.
        self._asked_at: datetime | None = None
        self._found: str | None = None
        self._doubted = False

    async def stopped(self, *, paused: bool) -> None:
        """The login reads nothing now: it waits by itself, or it is out."""
        self._asked_at = None
        await self._settle("degraded" if paused else "unavailable")

    async def look(self, now: datetime) -> Failed | None:
        """Record how reading stands, asking for her own account when that is due. Answers a
        failure that stops the login, for the poller to act on."""
        own = await self._source.own_account()
        if own is None:
            self._asked_at = None
            await self._settle("unavailable")
            return None
        if self._doubted or self._asked_at is None or now - self._asked_at >= OWN_READ_EVERY:
            if not self._afford(self._source.probe_cost + 2):
                return None
            self._asked_at = now
            answer = await self._ask(own)
            if isinstance(answer, Failed):
                return answer
            await self._settle(answer)
        elif self._found is not None:
            await self._settle(self._found)
        return None

    async def _ask(self, own: Account) -> str | Failed:
        """Each way she reads, once, because one of them can break alone."""
        source = self._source
        answers = []
        for stage, cost, read in (
            ("probe", source.probe_cost, lambda: source.probe(account=own)),
            ("story", 1, lambda: source.story(account=own)),
            ("items", 1, lambda: source.list_items(account=own, after=None)),
        ):
            answer, _ = await self._call(stage, cost, read)
            if isinstance(answer, Probe) and answer.rate_limited:
                return Failed(FailureKind.BACK_OFF, "rate_limited")
            if isinstance(answer, Failed) and answer.kind in _STOPS:
                return answer
            answers.append(not isinstance(answer, Failed))
        return "up" if all(answers) else "degraded" if any(answers) else "unavailable"

    async def _settle(self, found: str) -> None:
        """One bad answer is not an outage: it is said when the next one is bad too."""
        if found != "up" and found != self._found and not self._doubted:
            self._doubted = True
            return
        self._doubted = False
        self._found = found
        await self._say(found)
