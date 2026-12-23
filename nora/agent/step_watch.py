"""Says which step a turn is at, on a surface that tells the person who waits for it
(docs/design/web/chat.md «While she works»)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from strands.hooks import (
    AgentInitializedEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.domain.turn_step import TurnStep

log = logging.getLogger("nora.agent.step_watch")

#: How long one step may take to be recorded before it is given up.
WRITE_TIMEOUT_SECONDS = 5.0


#: Looks things up, and is no `read_only` tool because a page can be acted on through it.
_BROWSE = "web_browse"


def _her_own(tool: str) -> bool:
    """Whether `tool` only readies her for the work, which leaves her step what it was."""
    spec = NATIVE_TOOLS.get(tool)
    return spec is not None and spec.tool_class == "runtime"


def _step_of(tool: str, tool_input: Any) -> TurnStep | None:
    """What calling `tool` is in the four words; None for an effect or an outside server's tool."""
    if tool == "message_send":
        elsewhere = isinstance(tool_input, dict) and tool_input.get("room") is not None
        return "drafting" if elsewhere else "writing"
    spec = NATIVE_TOOLS.get(tool)
    return "looking" if tool == _BROWSE or (spec is not None and spec.read_only) else None


class StepWatch(HookProvider):
    """One turn's steps. The turn never waits for a write: one runs at a time beside it, and takes
    up the newest step when it is done. A call shows from its beginning, before the guard has seen
    it whole, so one that is refused may have shown its step for a moment."""

    def __init__(
        self, record: Callable[[TurnStep | None], Awaitable[None]],
        spawn: Callable[[Coroutine[Any, Any, None]], Any],
        *, within: float = WRITE_TIMEOUT_SECONDS,
    ) -> None:
        self._record, self._spawn, self._within = record, spawn, within
        self._now: TurnStep | None = None
        self._told: TurnStep | None = None
        self._writing = False

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AgentInitializedEvent, self._begun)
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(BeforeToolCallEvent, self._before_tool)

    def at(self, step: TurnStep | None) -> None:
        self._now = step
        if self._now != self._told and not self._writing:
            self._writing = True
            self._spawn(self._tell())

    async def _tell(self) -> None:
        try:
            while self._told != self._now:
                self._told = self._now
                try:
                    await asyncio.wait_for(self._record(self._told), self._within)
                except Exception as exc:  # noqa: BLE001 — a step is never worth her turn
                    log.warning("a turn's step was not recorded: %s", type(exc).__name__)
        finally:
            self._writing = False

    def _begun(self, event: AgentInitializedEvent) -> None:
        # Only the stream says that she began to write: the hooks hear of a call once it is whole.
        if hasattr(event.agent.model, "on_tool_begun"):
            event.agent.model.on_tool_begun = self._calls
        else:  # a model whose own events name a call as it begins
            event.agent.callback_handler = self._streamed

    def _streamed(self, **event: Any) -> None:
        if tool := (event.get("current_tool_use") or {}).get("name"):
            self._calls(tool)

    def _calls(self, tool: str, tool_input: Any = None) -> None:
        if not _her_own(tool):
            self.at(_step_of(tool, tool_input))

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        if not event.cancel:
            self.at("reading")

    def _before_tool(self, event: BeforeToolCallEvent) -> None:
        if not event.cancel_tool:
            self._calls(event.tool_use.get("name", ""), event.tool_use.get("input"))


def begin(
    adapter: Any, spawn: Callable[[Coroutine[Any, Any, None]], Any],
) -> tuple[StepWatch, ...]:
    """The hook that tells `adapter`'s person of the turn's steps, already at the first; none for
    an adapter that does not say them."""
    record = getattr(adapter, "at_step", None)
    if record is None:
        return ()
    watch = StepWatch(record, spawn)
    watch.at("reading")
    return (watch,)
