"""The quiet look (docs/design/cognition/loop.md): the turn that answers, opened when a room went
quiet after people spoke and nobody called Nora. Each unaddressed message owes a look for when the
room has been quiet that long; a later message makes it void, so a spell has one."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.engagement import EngageDecision, EngagementRequest, QuietLook
from nora.domain.models import NormalizedMessage
from nora.infra.sql.quiet_spell import quiet_spell
from nora.policy import Policy


class QuietLooks:
    """Wired only while the switch is on. `seconds`: how long a room is quiet before a look."""

    def __init__(
        self, engine: AsyncEngine, policy: Policy, seconds: float,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._engine, self._policy, self._quiet = engine, policy, timedelta(seconds=seconds)
        self._now = now  # the queue's own time, which its rows are due by

    def owed(self, message: NormalizedMessage, decision: EngageDecision) -> datetime | None:
        """When a look at what was just said is due; None where Nora may not speak unasked."""
        if (not decision.ambient or message.conversation_type != "group" or message.voice
                or message.edit_of is not None or not self._may_speak(message)):
            return None
        return self._now() + self._quiet

    def _may_speak(self, message: NormalizedMessage) -> bool:
        return self._policy.proactive_allowed(
            platform=message.platform, conversation_id=message.conversation_id)

    async def _words(self, work: Any, message: NormalizedMessage) -> tuple[str, ...] | None:
        await self._policy.refresh()
        if not self._may_speak(message):
            return None
        return await quiet_spell(
            self._engine, platform=work.platform, account_key=work.account_key,
            conversation_id=work.conversation_id, row_id=work.payload["message_row_id"],
            gap_ms=int(self._quiet.total_seconds() * 1000))

    async def take(self, work: Any, message: NormalizedMessage) -> QuietLook | None:
        """The look that is due, or None when its spell is over or was never one."""
        words = await self._words(work, message)
        if words is None:
            return None
        still: Callable[[], Awaitable[bool]] = partial(self._still, work, message)
        return QuietLook("\n".join(words), still)

    async def _still(self, work: Any, message: NormalizedMessage) -> bool:
        return await self._words(work, message) is not None


async def taken(runner: Any, work: Any, request: EngagementRequest) -> EngagementRequest | None:
    """The claimed look, ready to run; None when it is void or switched off, and so is ended."""
    look = await runner._looks.take(work, request.message) if runner._looks is not None else None
    if look is None:
        await runner._finish(work, "intentional_skip", {"admission": "no_quiet_spell"})
        return None
    return replace(request, look=look)
