"""What becomes of a turn that access, a stop or a fault cut off: it runs again whole only when
that repeats nothing. A tool that may have changed something, or words of hers in the room, keep it
from running again; it then ends as a failure an operator can see."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from nora.agent.lasting_calls import NOT_RECORDED, LastingCalls
from nora.agent.reply_access import ACCESS_UNAVAILABLE, TIMED_OUT, UNANSWERED, ReplyAccess
from nora.domain.room_hold import CURRENT_HOLD
from nora.memory import ActRefused

from .stages import deliver

log = logging.getLogger("nora.engagement.run_again")
#: The outcomes of a run that failed by itself, which the queue tries again.
_FAILED = ("llm_error", "handler_error")


class RunAgain:
    """One turn's record of what it may have left behind. `durable`: a queue can run it again.
    `keeps_lines`: words of hers here are settled when it does, so they do not stop it.
    `note` keeps the record for the next run; False: this one may not go on."""

    def __init__(
        self, permit: ReplyAccess, *, durable: bool, keeps_lines: bool = False,
        note: Callable[[bool], Awaitable[bool]] | None = None,
    ) -> None:
        self.permit = permit
        self._durable = durable
        self.handle: deliver.DeliveryHandle | None = None
        self._keeps_lines = keeps_lines
        self.calls = LastingCalls(self.begin)
        self.cut_off = False  # by whoever stops her, and not by a deadline or a fault of the turn
        self._ended, self._slow = "", False
        self._note, self._begun, self._one = note, note is None, asyncio.Lock()
        self._unrecorded = False

    def end(self, disposition: dict[str, str] | None, spent: float) -> None:
        """The run's outcome, and the share of its time that the model took."""
        self._ended, self._slow = (disposition or {}).get("value", ""), spent > 0.5

    async def begin(self) -> bool:
        """Before anything that may last: have it kept once, or let it not be done."""
        async with self._one:
            if not self._begun and self._note is not None:
                self._begun = True  # while the write runs, a stop cannot tell whether it landed
                try:
                    self._begun = await self._note(False)
                except Exception as error:  # noqa: BLE001 — what is not kept may not be done
                    self._begun = False
                    log.error("a turn's first act could not be recorded (%s)", type(error).__name__)
                self._unrecorded = not self._begun
        return self._begun

    async def allowed(self) -> bool:
        """`ReplyAccess.allowed`, with the send kept before it goes. A line that is settled when
        the turn runs again needs no such record: the line is one."""
        if not await self.permit.allowed():
            return False
        if not self._keeps_lines and not await self.begin():
            raise ActRefused(NOT_RECORDED)
        return True

    @property
    def left_nothing(self) -> bool:
        said = self.permit.let_out and not self._keeps_lines
        return self._durable and not (self._begun and (said or self.calls.any))

    @property
    def put_off(self) -> bool:
        """Whether the run was only interrupted, so that nothing of it is kept as an outcome."""
        return self.waits or self.unheard or (self.cut_off and self.left_nothing)

    @property
    def unheard(self) -> bool:
        """Whether her hold on the room ran out before anything of the run was begun outside: what
        speaks says so on the hold just before it asks the platform."""
        hold = CURRENT_HOLD.get()
        return (self._durable and hold is not None and hold.lost and not hold.spoke
                and not self.calls.any and self.disposition(self._ended) in ("vetoed", *_FAILED))

    async def settle(self, ended: str) -> str:
        """The run's disposition. What was kept before a send that never left is taken back, for
        the next run to read."""
        if self._begun and self._note is not None and self.unheard:
            await self._note(True)
        return self.disposition(ended)

    @property
    def owed(self) -> bool:
        """Whether the answer is still owed only because access could not be asked."""
        return (self.permit.unanswered and self.handle is not None
                and deliver.nothing_answered(self.handle))

    @property
    def waits(self) -> bool:
        """Whether the turn runs again whole once access can be asked."""
        return self.owed and self.left_nothing

    def disposition(self, ended: str) -> str:
        if self._unrecorded and ended in ("vetoed", "silent"):
            ended = "handler_error"  # nothing was refused: it could not be done now
        if self._slow and not self.cut_off and ended in _FAILED:
            ended = TIMED_OUT
        return ACCESS_UNAVAILABLE if self.waits else UNANSWERED if self.owed else ended
