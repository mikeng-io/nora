"""Whether Nora can read a network, for the status page (docs/design/web/status.md).

She asks for her own account, which every login can read. So the answer is about her login and
the ways she reads, and never moves with who is followed or when somebody posts.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from nora.domain.ports import SocialSource
from nora.domain.social_stream import Failed, FailureKind, Probe

#: How often she reads her own account. In between the last answer stands.
OWN_READ_EVERY = timedelta(hours=1)
#: How long it stands where the next read has to wait: for room under the hourly limit, or for a
#: pause to end.
ANSWER_STANDS = 2 * OWN_READ_EVERY

#: The poller's own way to call: counted against its hourly limit, and never two at once.
Call = Callable[[Any, int, Callable[[], Awaitable[Any]]], Awaitable[tuple[Any, int]]]


class SocialReadingHealth:
    def __init__(
        self, *, source: SocialSource, call: Call, afford: Callable[[int], bool],
        clean: Callable[[], Awaitable[None]], say: Callable[[str], Awaitable[None]],
    ) -> None:
        self._source = source
        self._call = call
        self._afford = afford
        self._clean = clean
        self._say = say
        self._asked_at: datetime | None = None
        self._found: str | None = None
        # One bad answer is not an outage: it is said when the next one is bad too.
        self._doubted = False

    async def stand(self, now: datetime, *, out: bool) -> None:
        """Say how reading stands, without a call to the network. `out`: the poller's own word
        that its login may not read."""
        if out or await self._source.own_account() is None:
            self._asked_at = None
            await self._settle("unavailable")
        elif self._asked_at is None:
            self._found = None
        elif self._found is not None and not self._doubted \
                and now - self._asked_at < ANSWER_STANDS:
            await self._say(self._found)

    async def ask(self, now: datetime) -> Failed | None:
        """Read her own account in each way she reads others', when that is due. Answers a
        failure that stops the login, for the poller to act on."""
        due = self._asked_at is None or now - self._asked_at >= OWN_READ_EVERY
        if not (due or self._doubted) or not self._afford(self._source.probe_cost + 2):
            return None
        own = await self._source.own_account()
        if own is None:
            return None
        self._asked_at = now
        source, good = self._source, []
        for stage, cost, read in (
            ("probe", source.probe_cost, lambda: source.probe(account=own)),
            ("story", 1, lambda: source.story(account=own)),
            ("items", 1, lambda: source.list_items(account=own, after=None)),
        ):
            answer, _ = await self._call(stage, cost, read)
            if isinstance(answer, Probe) and answer.rate_limited:
                answer = Failed(FailureKind.BACK_OFF, "rate_limited")
            if isinstance(answer, Failed) and answer.kind in (
                FailureKind.HALT, FailureKind.BACK_OFF,
            ):
                await self._settle(
                    "degraded" if answer.kind is FailureKind.BACK_OFF else "unavailable")
                return answer
            if isinstance(answer, Probe):
                # As a member's does, it ends the doubling: a read that is turned away hourly must
                # not lengthen the pause that everybody waits for.
                await self._clean()
            # Without its counts a profile never tells her of a new post.
            good.append(answer.counts_available if isinstance(answer, Probe)
                        else not isinstance(answer, Failed))
        await self._settle("up" if all(good) else "degraded" if any(good) else "unavailable")
        return None

    async def _settle(self, found: str) -> None:
        if found != "up" and found != self._found and not self._doubted:
            self._doubted = True
            return
        self._doubted = False
        self._found = found
        await self._say(found)
