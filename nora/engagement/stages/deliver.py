"""Build the guard before invocation because the agent needs its hook. Check delivery afterwards,
distinguishing capped turns from missing sends. Keep hooks in the agent layer to avoid importing
Strands into engagement."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any

from nora.agent.guards import Deliverer, ReplyGuard, ToolCallLog
from nora.agent.links import LinkCarry
from nora.agent.outbound import OutboundComposer
from nora.agent.reasoning_strip import ReasoningStripWatch
from nora.doctrine.loader import Doctrine
from nora.domain.audience import TAG
from nora.domain.models import ConversationTarget
from nora.obs.tracing import annotate, span

log = logging.getLogger("nora.engagement.deliver")


@dataclass
class DeliveryHandle:
    """Share one link carrier between tools and delivery and expose it here to make that wiring
    visible."""

    deliverer: Deliverer
    guard: ReplyGuard
    links: LinkCarry
    tool_call_log: ToolCallLog
    # Construct at the common delivery boundary so all declared callers receive the same
    # instrumentation.
    reasoning_watch: ReasoningStripWatch


def build(
    *,
    store: Any,
    adapter: Any,
    target: ConversationTarget,
    doctrine: Doctrine,
    canary: str,
    tag_id: str,
    nora_sender_id: str,
    conversation_id: str,
    budgets: Mapping[str, int],
    terminal: Collection[str],
    metrics: Any,
    audience: str,
    composer: OutboundComposer | None,
    forced_first_tool: str | None = None,
    on_delivered: Any = None,
    cacheable_tools: frozenset[str] = frozenset(),
    tool_call_log_store: Any = None,
    reasoning_strip_store: Any = None,
    send_permitted: bool | Callable[[], Awaitable[bool]] = True,
    param_names: Mapping[str, frozenset[str]] | None = None,
    intent: str | None = None,
    content_checks: bool = True,
    here: str | None = None,
) -> DeliveryHandle:
    """Require audience so heartbeat failures cannot count against tags. Require an explicit
    composer choice because an accidental omission would silently disable decoration. None opts
    out."""
    # Share one turn-local carrier between the tools that earn links and the deliverer.
    links = LinkCarry()
    deliverer = Deliverer(
        store=store, adapter=adapter, target=target, doctrine=doctrine, canary=canary,
        tag_id=tag_id, nora_sender_id=nora_sender_id,
        # Read the latch and guard cap from the same budget so they cannot drift. A missing send
        # budget is a wiring error that a fallback would hide.
        message_cap=budgets["message_send"],
        audience=audience,
        metrics=metrics,
        # Notify immediately so success need not wait for a discarded model call. None skips
        # notification.
        on_delivered=on_delivered,
        composer=composer,
        links=links,
        send_permitted=send_permitted,
        intent=intent,
        content_checks=content_checks,
    )
    # Read budgets and terminal flags together from the same registry.
    guard = ReplyGuard(
        conversation_id=conversation_id, budgets=budgets, terminal=terminal,
        deliverer=deliverer, metrics=metrics, forced_first_tool=forced_first_tool,
        param_names=param_names,
        here=here,
        # Only a turn that answers someone delivers the draft that ends it early.
        gives_up=audience == TAG,
    )
    tool_call_log = ToolCallLog(
        conversation_id=conversation_id, conversation_type=target.conversation_type,
        tag_id=tag_id, cacheable=cacheable_tools, store=tool_call_log_store,
        metrics=metrics,
    )
    # Reuse the audience as the path label so identities agree. A missing store keeps counters but
    # writes no row.
    reasoning_watch = ReasoningStripWatch(
        path=audience, tag_id=tag_id, store=reasoning_strip_store, metrics=metrics,
    )
    return DeliveryHandle(
        deliverer=deliverer, guard=guard, links=links, tool_call_log=tool_call_log,
        reasoning_watch=reasoning_watch,
    )


def nothing_answered(handle: DeliveryHandle) -> bool:
    """A heads-up leaves the answer outstanding even after a successful send."""
    # An unresolved send vetoes: a send killed mid-wire may already be in the room.
    return (bool(handle.guard.answer_still_owed)
            and not getattr(handle.deliverer, "send_unresolved", False))


async def send_unsent_words(handle: DeliveryHandle) -> bool:
    """Send what she wrote in a call that its card kept back, when no later send took its place.
    True when words arrived. They come before any prose of hers: they are what she meant to say."""
    # An unresolved send vetoes: it may be these very words, already in the room.
    if not handle.guard.words_unsent or handle.deliverer.send_unresolved:
        return False
    unsent = handle.deliverer.unsent
    answered = await unsent.send() if unsent is not None else None
    if answered is None:
        return False
    log.info("sent the words of a call its card had kept back")
    handle.guard.words_went(answered=answered)
    return True


# Copy cap reasons because engagement cannot import Strands. Keep them aligned with the SDK to
# distinguish truncation from voluntary completion.
BUDGET_STOP_REASONS = frozenset({
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
})


def truncation_reason(*, stop_reason: str | None, completed: bool) -> str | None:
    """Report interruptions after delivery because a cutoff between messages otherwise looks
    successful. None means normal completion."""
    if stop_reason in BUDGET_STOP_REASONS:
        return stop_reason
    if completed:
        return None
    return "invocation_failed" if stop_reason is None else "pipeline_error"


def check_outcome(
    *,
    deliverer: Deliverer,
    tag_id: str,
    platform: str,
    metrics: Any,
    stop_reason: str | None,
    audience: str,
    llm_state: Any = None,
) -> bool:
    """Distinguish actual delivery from attempts. Require the stop reason because Strands can return
    normally at a cap, making termination look like chosen silence. Require the audience to keep
    fire failures out of the tag budget."""
    # Use the last outcome to separate intentional silence, local refusal and platform failure. An
    # empty string means no call.
    with span(
        "engagement.deliver",
        **{"nora.tag_id": tag_id, "nora.platform": platform, "nora.audience": audience},
    ):
        delivered = deliverer.delivered
        if not delivered:
            # Check called because a guard refusal never reaches the platform and would otherwise
            # count twice.
            if not deliverer.called:
                reason = stop_reason if stop_reason in BUDGET_STOP_REASONS else "no_send_call"
                log.warning("%s (tag=%s); dropping the model's text", reason, tag_id)
                metrics.inc(
                    "nora_silent_failures_total", reason=reason, platform=platform,
                    audience=audience,
                )
        elif llm_state is not None:  # a delivered reply implies a successful invocation
            llm_state.last_success_at = time.time()
        annotate(**{
            "nora.delivered": delivered,
            "nora.outcome": deliverer.last_outcome or "no_send_call",
            "nora.called": deliverer.called,
            "nora.attempted": deliverer.attempted,
        })
        return delivered
