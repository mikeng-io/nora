"""Production hook seam for eval-only facts the SDK spans cannot own."""

from __future__ import annotations

from typing import Any, cast

from strands.hooks import (
    AfterModelCallEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookOrder,
    HookProvider,
    HookRegistry,
)
from strands.types._events import ToolResultEvent
from strands.types.tools import AgentTool

from .eval_span import add_eval_event, capture_active
from .replay_capture import _argument_validation_failure, current_attempt, current_invocation


def _call_id(attempt: str | None) -> str | None:
    if attempt is None:
        return None
    invocation, call, _ = attempt.rsplit(":", 2)
    return f"{invocation}:{call}"


def _ids() -> dict[str, Any]:
    attempt = current_attempt()
    return {
        "invocation_id": current_invocation(),
        "attempt_id": attempt,
        "call_id": _call_id(attempt),
    }


class _ValidationObserver:
    """A transparent tool proxy that observes SDK input validation inside its span."""

    def __init__(self, tool: Any) -> None:
        self._tool = tool

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tool, name)

    async def stream(self, tool_use: dict[str, Any], invocation_state: dict[str, Any],
                     **kwargs: Any):
        async for event in self._tool.stream(tool_use, invocation_state, **kwargs):
            if isinstance(event, ToolResultEvent) and _argument_validation_failure(event.exception):
                add_eval_event("tool_finished", {
                    **_ids(),
                    "tool": tool_use,
                    "result": event.tool_result,
                    "retry": False,
                    "error_type": type(event.exception).__name__ if event.exception else None,
                    "argument_validation": "rejected_before_dispatch",
                })
            yield event


class SpanParityHooks(HookProvider):
    """Write lifecycle facts to the live span while the cycle is still open.

    The provider is always registered by the production constructors. Every
    write inside it is gated by `add_eval_event`, so outside the eval capture
    context it is inert.
    """

    def __init__(self) -> None:
        self._cancelled_attempts: set[str] = set()

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.before_model)
        registry.add_callback(
            AfterModelCallEvent, self.after_model, order=HookOrder.SDK_LAST
        )
        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_model(self, event: BeforeModelCallEvent) -> None:
        ids = _ids()
        if event.cancel and ids["attempt_id"]:
            self._cancelled_attempts.add(ids["attempt_id"])
        add_eval_event("call_started", {**ids, "cancelled": event.cancel})
        if event.cancel:
            add_eval_event("call_cancelled", {**ids, "reason": event.cancel})

    def after_model(self, event: AfterModelCallEvent) -> None:
        ids = _ids()
        cancelled = (
            (event.stop_response is not None and event.stop_response.stop_reason == "cancelled")
            or (ids["attempt_id"] in self._cancelled_attempts)
        )
        self._cancelled_attempts.discard(ids["attempt_id"] or "")
        add_eval_event("call_finished", {
            **ids,
            "retry": event.retry,
            "error_type": type(event.exception).__name__ if event.exception else None,
            "cancelled": cancelled,
        })

    def before_tool(self, event: BeforeToolCallEvent) -> None:
        if event.cancel_tool:
            add_eval_event("tool_started", {
                "invocation_id": current_invocation(),
                "attempt_id": current_attempt(),
                "tool": event.tool_use,
                "cancelled": event.cancel_tool,
            })
            return
        if event.selected_tool is not None and capture_active():
            event.selected_tool = cast(AgentTool, _ValidationObserver(event.selected_tool))
