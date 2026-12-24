"""What becomes of a turn that access stopped: it runs again whole only when that repeats
nothing. A tool that may have changed something, or words of hers in the room, keep it from
running again; it then ends as a failure an operator can see."""

from __future__ import annotations

from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.reply_access import ACCESS_UNAVAILABLE, ReplyAccess

from .stages import deliver

#: The turn's answer was kept back and it may not run again.
UNANSWERED = "unanswered"

#: What these do here waits for the turn's own access question, which knows whether it left.
_ASKS_FIRST = frozenset({"message_send", "poll_create", "poll_vote"})


def may_last(tool: str, tool_input: Any) -> bool:
    """Whether this call may leave something behind. An outside server's tool may."""
    if tool in _ASKS_FIRST:  # words for another room leave under that room's own question
        return isinstance(tool_input, dict) and tool_input.get("room") is not None
    spec = NATIVE_TOOLS.get(tool)
    return spec is None or spec.side_effect_state != "none"


class RunAgain(HookProvider):
    """One turn's record of what it may have left behind. `durable`: a queue can run it again.
    `keeps_lines`: words of hers in this room are settled when it does, so they do not stop it."""

    def __init__(self, permit: ReplyAccess, *, durable: bool, keeps_lines: bool = False) -> None:
        self.permit = permit
        self._durable = durable
        self.handle: deliver.DeliveryHandle | None = None
        self._keeps_lines = keeps_lines
        self._lasting = False

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_tool)

    def _before_tool(self, event: BeforeToolCallEvent) -> None:
        """Counted as the call begins: one cut off by the turn's deadline may have acted too."""
        if not event.cancel_tool:
            use = event.tool_use
            self._lasting |= may_last(use["name"], use.get("input"))

    @property
    def owed(self) -> bool:
        """Whether the answer is still owed only because access could not be asked."""
        return (self.permit.unanswered and self.handle is not None
                and deliver.nothing_answered(self.handle))

    @property
    def waits(self) -> bool:
        """Whether the turn runs again whole."""
        said = self.permit.let_out and not self._keeps_lines
        return self._durable and self.owed and not said and not self._lasting

    def disposition(self, ended: str) -> str:
        return ACCESS_UNAVAILABLE if self.waits else UNANSWERED if self.owed else ended
