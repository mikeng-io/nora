"""The quiet look (docs/design/cognition/loop.md): the turn that answers, opened when a room went
quiet after people spoke and nobody called Nora. Each unaddressed message owes one, for when the
room has been quiet that long; a later message makes it void, so a spell of talk has one. Nobody
waits for a look, so it is tried once, by a worker that no call needs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app import turn_access
from nora.domain.actions import ActionOwner
from nora.domain.engagement import QUIET_LOOK, QuietLook
from nora.domain.models import DeliveryStatus, NormalizedMessage, TranscriptRow
from nora.domain.ports import EngageDecision, RecordStore
from nora.domain.room_hold import HoldLost
from nora.engagement.slots import RoomHold
from nora.infra.sql.quiet_looks import message_on_its_way, messages_with_looks
from nora.policy import Policy

log = logging.getLogger("nora.app.quiet_look")

#: How far back one spell is read. A longer talk is read by its newest lines.
_LINES = 40
#: Words of Nora's that nobody got are no part of a talk.
_SAID = (DeliveryStatus.SENT, DeliveryStatus.UNCERTAIN)


class QuietLooks:
    """Wired only while the switch is on. `seconds`: how long a room is quiet before a look."""

    def __init__(
        self, engine: AsyncEngine, records: RecordStore, policy: Policy, seconds: float,
    ) -> None:
        self._engine, self._records, self._policy = engine, records, policy
        self._quiet = timedelta(seconds=seconds)
        self.running: dict[tuple[str, str], RoomHold] = {}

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

    async def _lines(self, message: NormalizedMessage, own: int) -> list[TranscriptRow]:
        """The room's lines, newest first; none when the look's message is not the last said."""
        await self._policy.refresh()
        # Asked before the record is read, or a message written in between is in neither.
        if not self._may_speak(message) or await message_on_its_way(
                self._engine, platform=message.platform, conversation_id=message.conversation_id):
            return []
        recent = await self._records.recent(conversation_id=message.conversation_id, limit=_LINES)
        # As they arrived, whatever a sender's clock says.
        lines = sorted(recent, key=lambda row: row.id, reverse=True)
        last = next((row.id for row in lines if not row.is_nora), None)
        return lines if last == own else []

    async def _spell(self, work: Any, message: NormalizedMessage) -> str | None:
        """What was said since the room was last quiet; None when a line there owes no look."""
        lines = [row for row in await self._lines(message, work.payload["message_row_id"])
                 if not row.is_nora or row.delivery_status in _SAID]
        if not lines:
            return None
        spell, gap_ms = [lines[0]], self._quiet.total_seconds() * 1000
        for row in lines[1:]:
            if spell[-1].ts - row.ts >= gap_ms:
                break
            spell.append(row)
        looks = await messages_with_looks(
            self._engine, platform=work.platform, conversation_id=work.conversation_id,
            until=work.id)
        if not {row.id for row in spell} <= looks:  # words of Nora's, or words to her
            return None
        return "\n".join(row.body for row in reversed(spell) if row.body)

    async def run(self, runner: Any, work: Any, room: tuple[str, str]) -> tuple[str, str]:
        """Take the look, if it is still one: the state its work ends in, and how it ended."""
        request = turn_access.request_of(work)
        if (words := await self._spell(work, request.message)) is None:
            return "intentional_skip", "no_quiet_spell"
        hold = await runner._slots.try_acquire(room)
        if hold is None:
            return "intentional_skip", "room_busy"

        async def still() -> bool:
            try:
                return bool(await self._lines(request.message, work.payload["message_row_id"]))
            except Exception as error:  # noqa: BLE001 — a room not read is not known to be quiet
                log.warning("whether a room is still quiet was not read (%s)", type(error).__name__)
                return False

        hold.still, self.running[room] = still, hold
        try:
            ended = await hold.run(runner._engagement.run_durable(
                QuietLook(**vars(request), words=words), persisted_admission={"verdict": "RUN_NOW"},
                bound_adapter=runner._adapters[work.platform].bind_owner(
                    ActionOwner("work", f"w-{work.id}", work.generation)),
                event_id=work.event_id, slot_key=room))
        finally:
            del self.running[room]
            await runner._slots.release_and_dispatch(room)
        if hold.lost and not hold.spoke:
            raise HoldLost
        return ("done" if ended in ("message_send", "silent") else "intentional_skip"), ended


def lanes(looks: QuietLooks | None) -> tuple[tuple[frozenset[str], bool, int], ...]:
    """The queue's one worker for looks, beside those of `bridge_queue._LANES`; none while off."""
    return () if looks is None else ((frozenset({QUIET_LOOK}), False, 1),)


def make_way(looks: QuietLooks | None, room: tuple[str, str]) -> None:
    """A call wants the room: end the look that runs there, unless it has spoken."""
    hold = looks.running.get(room) if looks is not None else None
    if hold is not None and not hold.spoke:
        hold.lose()


async def run(runner: Any, work: Any, key: tuple[str, str]) -> None:
    """One try: what was begun before, or breaks off, or fails, has ended."""
    state, how = "intentional_skip", "broken_off"
    if runner._looks is not None and not work.attempts:
        try:
            state, how = await runner._looks.run(runner, work, runner._slots.key(key))
        except HoldLost:
            pass
        except Exception as error:  # noqa: BLE001 — nobody waits for it, so nothing is tried again
            log.warning("a look at a quiet room failed (%s)", type(error).__name__)
    await runner._finish(work, state, {"disposition": how})
