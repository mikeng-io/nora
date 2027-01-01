"""How a look at a room that went quiet ends: it says what it sends itself, and what else it wrote
is why it was silent."""

from __future__ import annotations

import dataclasses
from typing import Any

from nora.domain.decision_log import DecisionLogRecorder
from nora.domain.ports import EngagementRequest
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace

from .deliver import DeliveryHandle


async def complete(
    decisions: DecisionLogRecorder | None, *, request: EngagementRequest, handle: DeliveryHandle,
    ok: bool, stop_reason: str | None, final_text: str, trace: TagTrace,
    disposition: dict[str, str] | None, state: Any,
) -> None:
    said = handle.deliverer
    state.delivered = state.completed = said.delivered
    if said.delivered:
        trace = dataclasses.replace(trace, outcome=TOOL_DELIVERY_OUTCOME)
    elif ok:
        trace = dataclasses.replace(trace, outcome="vetoed" if said.called else "silent")
        words = "" if handle.guard.cancelled_model_call else final_text.strip()
        # Quoted, so that it is never read as one of code's own reasons.
        state.silence = said.last_outcome or (f"“{words}”" if words else "")
    else:
        state.failure_reason = stop_reason or "llm_error"
    state.trace = trace
    outcome = "message_send" if said.delivered else trace.outcome
    if decisions is not None:
        await decisions.record(
            writer="proactive_act", platform=request.message.platform,
            conversation_id=request.message.conversation_id, reason=outcome,
            verdict="spoke" if said.delivered else "silent" if ok else "failed",
        )
    if disposition is not None:
        disposition["value"] = outcome
