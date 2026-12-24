"""What becomes of a turn that access stopped: it runs again whole only when that repeats
nothing. A tool that may have changed something, or words of hers in the room, keep it from
running again; it then ends as a failure an operator can see."""

from __future__ import annotations

from nora.agent.lasting_calls import LastingCalls
from nora.agent.reply_access import ACCESS_UNAVAILABLE, ReplyAccess

from .stages import deliver

#: The turn's answer was kept back and it may not run again.
UNANSWERED = "unanswered"


class RunAgain:
    """One turn's record of what it may have left behind. `durable`: a queue can run it again.
    `keeps_lines`: words of hers in this room are settled when it does, so they do not stop it."""

    def __init__(self, permit: ReplyAccess, *, durable: bool, keeps_lines: bool = False) -> None:
        self.permit = permit
        self._durable = durable
        self.handle: deliver.DeliveryHandle | None = None
        self._keeps_lines = keeps_lines
        self.calls = LastingCalls()

    @property
    def owed(self) -> bool:
        """Whether the answer is still owed only because access could not be asked."""
        return (self.permit.unanswered and self.handle is not None
                and deliver.nothing_answered(self.handle))

    @property
    def waits(self) -> bool:
        """Whether the turn runs again whole."""
        said = self.permit.let_out and not self._keeps_lines
        return self._durable and self.owed and not said and not self.calls.any

    def disposition(self, ended: str) -> str:
        return ACCESS_UNAVAILABLE if self.waits else UNANSWERED if self.owed else ended
