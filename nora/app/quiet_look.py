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
from nora.domain.ports import RecordStore
from nora.infra.sql.quiet_looks import message_on_its_way, messages_with_looks
from nora.policy import Policy

#: How far back one spell is read. A longer talk is read by its newest lines.
_LINES = 40


class QuietLooks:
    """Wired only while the switch is on. `seconds`: how long a room is quiet before a look."""

    def __init__(
        self, engine: AsyncEngine, records: RecordStore, policy: Policy, seconds: float,
    ) -> None:
        self._engine, self._records, self._policy = engine, records, policy
        self._quiet = timedelta(seconds=seconds)

    def owed(self, message: NormalizedMessage, decision: EngageDecision) -> datetime | None:
        """When a look at what was just said is due; None where Nora may not speak unasked."""
        if (not decision.ambient or message.conversation_type != "group" or message.voice
                or message.edit_of is not None or not self._may_speak(message)):
            return None
        return datetime.now(UTC) + self._quiet

    def _may_speak(self, message: NormalizedMessage) -> bool:
        room = self._policy.conversation(message.platform, message.conversation_id)
        return room is not None and room.ambient and self._policy.proactive_allowed(
            platform=message.platform, conversation_id=message.conversation_id)

    async def _words(self, work: Any, message: NormalizedMessage) -> tuple[str, ...] | None:
        # What was said since the room was last quiet. None when the look's message is gone or no
        # longer the last, or when a line there opened no look: Nora's words, or words to her.
        await self._policy.refresh()
        if not self._may_speak(message):
            return None
        # Asked before the record is read, or a message written in between is in neither.
        if await message_on_its_way(
                self._engine, platform=work.platform, conversation_id=work.conversation_id):
            return None
        own: int = work.payload["message_row_id"]
        recent = await self._records.recent(conversation_id=work.conversation_id, limit=_LINES)
        # As they arrived, whatever a sender's clock says.
        rows = sorted(recent, key=lambda row: row.id, reverse=True)
        if not rows or rows[0].id != own:
            return None
        spell, gap_ms = [rows[0]], self._quiet.total_seconds() * 1000
        for row in rows[1:]:
            if spell[-1].ts - row.ts >= gap_ms:
                break
            spell.append(row)
        looks = await messages_with_looks(
            self._engine, platform=work.platform, conversation_id=work.conversation_id,
            until=work.id)
        if not {row.id for row in spell} <= looks:
            return None
        return tuple(row.body for row in reversed(spell) if row.body)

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
