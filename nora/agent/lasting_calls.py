"""Notices whether a turn called a tool that may have left something behind."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from nora.agent.catalog.entries import NATIVE_TOOLS

#: What these do here waits for the turn's own access question, which knows whether it left.
_ASKS_FIRST = frozenset({"message_send", "poll_create", "poll_vote"})
#: The outcome of what was not done because it could not be recorded first.
NOT_RECORDED = "not_recorded"


def may_last(tool: str, tool_input: Any) -> bool:
    """Whether this call may leave something behind. An outside server's tool may."""
    if tool in _ASKS_FIRST:  # words for another room leave under that room's own question
        return isinstance(tool_input, dict) and tool_input.get("room") is not None
    spec = NATIVE_TOOLS.get(tool)
    return spec is None or spec.side_effect_state != "none"


class LastingCalls(HookProvider):
    """`begins` is asked before each; where it says no, the call is not made."""

    def __init__(self, begins: Callable[[], Awaitable[bool]]) -> None:
        self.any = False
        self._begins = begins

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_tool)

    async def _before_tool(self, event: BeforeToolCallEvent) -> None:
        """Counted as the call begins: one cut off by the turn's deadline may have acted too."""
        if not event.cancel_tool:
            use = event.tool_use
            if may_last(use["name"], use.get("input")):
                self.any = True
                if not await self._begins():
                    event.cancel_tool = "It could not be recorded first, so it was not done."
