"""What becomes of a turn that access or a stop cut off: it runs again whole only when that
repeats nothing. A tool that may have changed something, or words of hers in the room, keep it from
running again; it then ends as a failure an operator can see."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from nora.agent.lasting_calls import NOT_RECORDED, LastingCalls
from nora.agent.reply_access import ACCESS_UNAVAILABLE, UNANSWERED, ReplyAccess
from nora.memory import ActRefused

from .stages import deliver

log = logging.getLogger("nora.engagement.run_again")


class RunAgain:
    """One turn's record of what it may have left behind. `durable`: a queue can run it again.
    `keeps_lines`: words of hers in this room are settled when it does, so they do not stop it.
    `begins` keeps that record where the next run reads it, and says whether this one may go on."""

    def __init__(
        self, permit: ReplyAccess, *, durable: bool, keeps_lines: bool = False,
        begins: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.permit = permit
        self._durable = durable
        self.handle: deliver.DeliveryHandle | None = None
        self._keeps_lines = keeps_lines
        self.calls = LastingCalls(self.begin)
        self.cut_off = False  # by whoever stops her, and not by a deadline or a fault of the turn
        self._begins, self._begun, self._one = begins, begins is None, asyncio.Lock()

    async def begin(self) -> bool:
        """Before anything that may last: have it kept once, or let it not be done."""
        async with self._one:
            if not self._begun and self._begins is not None:
                try:
                    self._begun = await self._begins()
                except Exception as error:  # noqa: BLE001 — what is not kept may not be done
                    log.error("a turn's first act could not be recorded (%s)", type(error).__name__)
        return self._begun

    async def allowed(self) -> bool:
        """`ReplyAccess.allowed`, with the send kept before it goes."""
        if not await self.permit.allowed():
            return False
        if not await self.begin():
            raise ActRefused(NOT_RECORDED)
        return True

    @property
    def left_nothing(self) -> bool:
        said = self.permit.let_out and not self._keeps_lines
        return self._durable and not said and not self.calls.any

    @property
    def again(self) -> bool:
        """Whether the turn runs again whole, so that this run is no end of it."""
        return self.waits or (self.cut_off and self.left_nothing)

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
        return ACCESS_UNAVAILABLE if self.waits else UNANSWERED if self.owed else ended
