"""Shared turn-execution scaffolding: mention rehydration, outbound decoration, recovery and trace
retention shared by the tag, fire and proactive turn paths."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Mapping
from typing import Any

from nora.agent.outbound import OutboundComposer
from nora.agent.toolkit.results import send_message_text
from nora.domain.models import TagContext
from nora.domain.ports import LinkPreviewSource, RosterSource
from nora.domain.tag_trace import TagTrace
from nora.engagement.mentions import MentionRenderer
from nora.engagement.stages import deliver


async def rehydrate_mentions(
    *, ctx: TagContext, display_name: str, access: Any, self_ids: frozenset[str],
    metrics: Any, content_checks: bool,
) -> TagContext:
    """Resolve mention placeholders before prompt rendering so the model sees real names."""
    return await MentionRenderer(
        display_name=display_name, access=access, self_ids=self_ids,
        metrics=metrics, content_checks=content_checks,
    ).rehydrate(ctx)


def outbound_composer(
    *, platform: str, conversation_id: str, metrics: Any, access: Any,
    rosters: Mapping[str, RosterSource], preview_source: LinkPreviewSource | None,
    content_checks: bool,
) -> OutboundComposer:
    """Build outbound decoration using the room's shared roster and preview source."""
    return OutboundComposer(
        platform=platform, conversation_id=conversation_id, metrics=metrics, access=access,
        roster_source=rosters.get(platform), preview_source=preview_source,
        content_checks=content_checks,
    )


async def recover_unrouted_reply(
    *, deliverer: Any, guard: Any, stop_reason: str | None, final_text: str,
    platform: str, tag_id: str, metrics: Any, unanswered: bool, logger: logging.Logger,
    fire: bool = False,
) -> bool:
    """Deliver completed unrouted prose when required tool choice returned only text."""
    # A cancelled call carries guard veto text and must never be delivered as authored prose.
    if (
        stop_reason == "end_turn"
        and not guard.cancelled_model_call
        and unanswered
        and final_text.strip()
        and await send_message_text(deliverer, final_text, source="recovered")
    ):
        metrics.inc("nora_recovered_replies_total", platform=platform)
        if fire:
            logger.warning(
                "fire turn recovered a reply written WITHOUT message_send (tag=%s, %d chars)",
                tag_id, len(final_text),
            )
        else:
            logger.warning(
                "recovered a reply the model wrote WITHOUT calling message_send "
                "(tag=%s, %d chars, after_heads_up=%s) — without a heads-up "
                "the route is not honouring tool_choice=required",
                tag_id, len(final_text), bool(getattr(guard, "reply_still_owed", False)),
            )
        return True
    return False


async def recover_failed_tag_turn(
    *, handle: deliver.DeliveryHandle, stop_reason: str | None, final_text: str,
    trace: TagTrace | None, platform: str, tag_id: str, metrics: Any,
    disposition: dict[str, str] | None, logger: logging.Logger,
) -> tuple[bool, str | None]:
    """Salvage a `max_tokens` partial reply or classify an unrecovered tag invocation failure."""
    # Preserve partial delivery and avoid duplicate sends; only `max_tokens` salvages her words.
    salvable = (
        stop_reason == "max_tokens"
        and deliver.nothing_answered(handle)
        and final_text.strip()
    )
    if salvable:
        if await handle.deliverer.deliver(final_text, source="salvaged"):
            metrics.inc("nora_salvaged_replies_total", platform=platform)
            logger.warning(
                "salvaged a partial reply cut off at max_tokens (tag=%s, %d chars)",
                tag_id, len(final_text),
            )
            return True, None
        # A delivery veto must leave the room silent.
        if disposition is not None:
            disposition["value"] = "vetoed"
        return False, "veto"
    failure_reason = stop_reason or (
        trace.outcome if trace is not None and trace.outcome else "llm_error"
    )
    if disposition is not None:
        disposition["value"] = "llm_error"
    return False, failure_reason


async def recover_cutoff_tag_turn(
    *, handle: deliver.DeliveryHandle, stop_reason: str | None, final_text: str,
    fallback: str, tag_id: str, metrics: Any, logger: logging.Logger,
) -> str | None:
    """Deliver drafted prose or a fallback notice when a tag turn hits a budget stop."""
    # Prefer usable model prose to the generic cutoff notice; fallback stays out of sent_texts.
    drafted = final_text.strip()
    if drafted and await handle.deliverer.deliver(drafted, source="drafted"):
        metrics.inc("nora_budget_drafts_delivered_total", reason=stop_reason)
        logger.warning(
            "delivered a draft from an exhausted loop (tag=%s, reason=%s, %d chars)",
            tag_id, stop_reason, len(drafted),
        )
        return None
    failure_reason = stop_reason or "cut_off"
    if (
        not handle.deliverer.delivered
        and deliver.nothing_answered(handle)
        and await handle.deliverer.deliver(fallback, source="fallback")
    ):
        metrics.inc("nora_loop_exhausted_fallbacks_total", reason=stop_reason)
    return failure_reason


def log_partial_reply(
    *, messages: int, stop_reason: str | None, completed: bool,
    platform: str, tag_id: str, metrics: Any, logger: logging.Logger, kind: str = "",
) -> None:
    """Record a partial-reply truncation warning and metric when a turn sent before cutting off."""
    if not messages:
        return
    reason = deliver.truncation_reason(stop_reason=stop_reason, completed=completed)
    if reason is None:
        return
    if kind:
        logger.warning(
            "partial_reply: %d %s message(s) sent, then %s (tag=%s)",
            messages, kind, reason, tag_id,
        )
    else:
        logger.warning(
            "partial_reply: %d message(s) sent, then %s (tag=%s)",
            messages, reason, tag_id,
        )
    metrics.inc("nora_partial_replies_total", reason=reason, platform=platform)


async def save_tag_trace(
    *, store: Any, trace: TagTrace, platform: str, conversation_id: str,
    unit: str | None, sent_message_ids: tuple[int, ...], timeout_seconds: float,
    logger: logging.Logger, tag_id: str | None = None,
    extra_fields: Mapping[str, Any] | None = None, metrics: Any = None,
    outcome_metric_label: str | None = None,
) -> TagTrace:
    """Stamp room provenance onto a trace and persist it under a bounded timeout."""
    source = f"{platform}:{conversation_id}"
    stamped = dataclasses.replace(
        trace,
        platform=platform,
        unit=unit,
        bound_rooms=(source,),
        sent_message_ids=sent_message_ids,
        **(dict(extra_fields) if extra_fields else {}),
    )
    if metrics is not None and outcome_metric_label is not None:
        metrics.inc("nora_tagtrace_writes_total", outcome=outcome_metric_label)
    # Bounded so a slow or down store cannot strand the room's queue.
    try:
        await asyncio.wait_for(store.save(stamped), timeout=timeout_seconds)
    except Exception:
        if tag_id is not None:
            logger.exception("tag trace save failed (tag=%s)", tag_id)
        else:
            logger.exception("fire turn trace could not be retained")
    return stamped
