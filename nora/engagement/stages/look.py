"""What a look at a room that went quiet does otherwise than an answer: it speaks only while the
room is still quiet, and it owes nobody a word."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nora.agent.before_sending import Answer
from nora.domain import audience
from nora.domain.decision_log import DecisionVerdict
from nora.domain.engagement import WENT_ON, EngagementRequest, QuietLook
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.memory import ActRefused

from . import deliver

log = logging.getLogger("nora.engagement.look")


def audience_of(request: EngagementRequest) -> str:
    """Whose turn it is in the metrics: a look answers nobody."""
    return audience.TAG if request.look is None else audience.PROACTIVE


async def may_send(look: QuietLook, ask: Callable[[], Awaitable[Answer]]) -> Answer:
    """What `ask` says while the room is still quiet; a look whose spell is over says nothing."""
    try:
        still = await look.still()
    except Exception as error:  # noqa: BLE001 — a room that cannot be read is not known to be quiet
        log.warning("whether a room is still quiet was not read (%s)", type(error).__name__)
        return "unsure"
    if not still:
        raise ActRefused(WENT_ON)
    return await ask()


@dataclass(frozen=True)
class End:
    outcome: str
    verdict: DecisionVerdict
    #: Why it failed; None when it spoke or chose silence.
    failure: str | None = None
    #: The room spoke while it ran, so it said nothing.
    went_on: bool = False


def ended(
    handle: deliver.DeliveryHandle, *, ok: bool, stop_reason: str | None, trace: TagTrace,
) -> End:
    """How it ended by what she sent herself: words that she did not send stay unsaid."""
    said = handle.deliverer
    if said.delivered:
        return End(TOOL_DELIVERY_OUTCOME, "spoke")
    if not ok:
        return End("llm_error", "failed", stop_reason or trace.outcome or "llm_error")
    went_on = said.last_outcome == WENT_ON
    if said.called and not went_on:
        return End("vetoed", "failed", "veto")
    cut_off = stop_reason if stop_reason in deliver.BUDGET_STOP_REASONS else None
    return End("silent", "silent", cut_off, went_on)
