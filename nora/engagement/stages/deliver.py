"""Stage: deliver — wraps `Deliverer` + `ReplyGuard` from `nora.agent.guards` (R-2/R-4). They
stay in `nora.agent`: both are `strands.HookProvider`s, and moving them into
`nora.engagement` would drag `strands` across the boundary
`tests/test_boundaries.py::test_strands_import_boundary` enforces —
`nora.engagement.pipeline`'s own docstring repeats this for the same reason.
"""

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
from nora.domain.models import ConversationTarget
from nora.obs.tracing import annotate, span

log = logging.getLogger("nora.engagement.deliver")


@dataclass
class DeliveryHandle:
    """What the invoke stage needs: `guard` as the agent's hook, `deliverer` as what
    `send_reply` calls into (and what `check_outcome` inspects afterwards), and `links` as
    the one object the TOOLS and the `Deliverer` must share.
    """

    deliverer: Deliverer
    guard: ReplyGuard
    links: LinkCarry
    tool_call_log: ToolCallLog
    # Built HERE for `tool_call_log`'s reason — this is the one
    # seam all declared delivery callers pass through
    # (`tests/architecture/test_only_two_paths_can_send.py` pins that set), so
    # building it here makes every path carry it. It is also the only place
    # that holds `audience`, which
    # is what the row's `path` column records.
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
    lookups: Collection[str] | None = None,
    param_names: Mapping[str, frozenset[str]] | None = None,
    intent: str | None = None,
    content_checks: bool = True,
) -> DeliveryHandle:
    """Build the pair `invoke` needs."""
    # DEC-89: one carrier per turn, built HERE because this is the only place
    # both users of it are in scope — the `Deliverer` below, and (via the
    # returned handle) the `ToolRegistry.build(links=...)` call the caller makes
    # next. Every declared caller uses this builder
    # (`tests/architecture/test_only_two_paths_can_send.py` pins that set), so
    # minting it here makes every path carry links.
    links = LinkCarry()
    deliverer = Deliverer(
        store=store, adapter=adapter, target=target, doctrine=doctrine, canary=canary,
        tag_id=tag_id, nora_sender_id=nora_sender_id,
        # THE MESSAGE CAP, and there is only one of it (DEC-32, DEC-42): the
        # `Deliverer`'s latch and `ReplyGuard`'s R-7 budget are the SAME number,
        # read here from the same mapping, so they cannot drift. `budgets`
        # is indexed, not `.get`-ed with a fallback — a registry with no
        # `send_reply` is a wiring fault, and a default would let it start and
        # then bound her replies by a number nobody chose.
        message_cap=budgets["send_reply"],
        audience=audience,
        metrics=metrics,
        # DEC-83: who to tell the moment a reply lands, so the ✅ does not wait
        # for the agent loop's last (discarded) model call. Optional and
        # defaulting to None — the fire path passes nothing, and a turn with no
        # observer delivers without notifying anyone.
        on_delivered=on_delivered,
        composer=composer,
        links=links,
        send_permitted=send_permitted,
        intent=intent,
        content_checks=content_checks,
    )
    # `budgets` and `terminal` travel together and come from the same place
    # (`ToolRegistry`) — what a tool costs and whether calling it ends the turn
    # are both properties of the tool, never of the guard (DEC-10, DEC-32).
    guard = ReplyGuard(
        conversation_id=conversation_id, budgets=budgets, terminal=terminal,
        deliverer=deliverer, metrics=metrics, forced_first_tool=forced_first_tool,
        lookups=lookups, param_names=param_names,
    )
    tool_call_log = ToolCallLog(
        conversation_id=conversation_id, conversation_type=target.conversation_type,
        tag_id=tag_id, cacheable=cacheable_tools, store=tool_call_log_store,
        metrics=metrics,
    )
    # `path=audience` rather than a literal or a second keyword: the two
    # production callers already declare which loop they are
    # (`"tag"` / `"participation"`), it is already required with no default for
    # the reason a second spelling of the same fact would undo, and a row
    # labelled with a different vocabulary than `nora_silent_failures_total`
    # could not be read beside it. `store=None` leaves the watch counting in
    # Prometheus and writing no row.
    reasoning_watch = ReasoningStripWatch(
        path=audience, tag_id=tag_id, store=reasoning_strip_store, metrics=metrics,
    )
    return DeliveryHandle(
        deliverer=deliverer, guard=guard, links=links, tool_call_log=tool_call_log,
        reasoning_watch=reasoning_watch,
    )


# The three `stop_reason` values that mean R-8's caps ended the turn, rather
# than the model doing so. Taken from `strands.types.event_loop.StopReason`,
# copied rather than imported because `nora.engagement` may not import
# `strands` (`tests/test_boundaries.py::test_strands_import_boundary`).
BUDGET_STOP_REASONS = frozenset({
    "limit_turns", "limit_total_tokens", "limit_output_tokens",
})


def truncation_reason(*, stop_reason: str | None, completed: bool) -> str | None:
    """Why a turn that had ALREADY sent something stopped — or None if it finished."""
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
    """Return True iff a reply was actually delivered."""
    # THE STRICT-SILENCE BOUNDARY. "She chose not to speak" (R-4/R-5: an empty
    # reply, the participation cooldown holding it, or a model that never
    # called `send_reply` at all) and "the send failed" (bytes that passed
    # every guard and the platform rejected) must be distinguishable in the
    # trace. `deliverer.last_outcome` (`nora.agent.guards.Deliverer`) carries
    # the distinction — it is the one field `Deliverer.deliver` writes on every
    # exit — so this reuses it rather than re-deriving a second reading of the
    # same turn: `""`
    # (never called) / `empty_reply` / `cooldown_held` read as HER choice;
    # `cap_spent` / `doctrine_leak` / `egress_block` / `audit_write_failed`
    # read as THIS PROCESS refusing to try; `send_failed` reads as the
    # PLATFORM; `sent` reads as delivered.
    with span(
        "engagement.deliver",
        **{"nora.tag_id": tag_id, "nora.platform": platform, "nora.audience": audience},
    ):
        delivered = deliverer.delivered
        if not delivered:
            # `called`, not `attempted`. `attempted`
            # asks whether a message reached the platform, so a turn whose every
            # reply was refused by R-4/R-6/R-18 answers False and would get
            # `no_send_call` ON TOP of the block already counted for it — two
            # silent-failure increments for one turn, the second of them false. She
            # did call the tool; a guard stopped her, and that is a different
            # failure with a different fix. This also makes `no_send_call` mean what
            # ADR-0006's open investigation reads it as meaning.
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
# Retained citation: R-2
# Retained citation: R-8
# Retained citation: R-23
# Retained citation: DEC-89
# Retained citation: DEC-42
# Retained citation: R-2
# Retained citation: DEC-42
# Retained citation: R-97
# Retained citation: R-99
# Retained citation: DEC-89
# Retained citation: DEC-32
# Retained citation: R-7
# Retained citation: DEC-83
