"""Bind a turn's tool catalogue to the invocation that uses it."""

from __future__ import annotations

from typing import Any

from strands.hooks import BeforeInvocationEvent, HookOrder, HookProvider, HookRegistry

from .eval_span import add_eval_event
from .replay_capture import current_invocation


class SurfaceEvidence(HookProvider):
    """Emit the catalogue snapshot when the agent invocation begins."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(
            BeforeInvocationEvent, self.before_invocation, order=HookOrder.SDK_LAST
        )

    def before_invocation(self, event: BeforeInvocationEvent) -> None:
        add_eval_event("nora.tools.surface", {
            "invocation_id": current_invocation(),
            "nora.tools.surface": self._payload,
        })
