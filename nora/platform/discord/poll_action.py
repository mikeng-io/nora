"""Discord polls through the message endpoint. Apps may not vote (Discord API, Poll Resource), so
only creation exists. The gateway's own copy of her message is dropped as hers, so a confirmed poll
is captured here from the created message, with the answer ids members' votes will name."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from nora.domain.models import ConversationTarget, EditTarget
from nora.domain.observations import Observation, PollPayload, SourceScope
from nora.domain.polls import LIMITS
from nora.domain.utf16 import utf16_len
from nora.platform.bridge import telemetry as bt
from nora.platform.bridge.service import ActionReply

from .snowflake import timestamp_ms

log = logging.getLogger("nora.platform.discord.poll")


async def create_poll(bridge: Any, target: ConversationTarget, r: Mapping[str, Any],
                      action_id: str) -> ActionReply:
    """Post the poll, then record its definition; a capture failure never unsends it."""
    question = str(r.get("question") or "")
    options = [str(o) for o in r.get("options") or ()]
    limits = LIMITS["discord"]
    if not question.strip() or utf16_len(question) > (limits.question_max or 0) or not (
            limits.min_options <= len(options) <= limits.max_options) or any(
            not o or utf16_len(o) > limits.option_max for o in options):
        return ActionReply("rejected", kind="bad_request", message="poll outside limits")
    multiple = bool(r.get("multiple"))
    result, body = await bridge._sender.poll(target, {
        "poll": {"question": {"text": question},
                 "answers": [{"poll_media": {"text": o}} for o in options],
                 "allow_multiselect": multiple, "duration": limits.open_hours},
        "allowed_mentions": {"parse": []}}, request_id=action_id)
    if not result.ok:
        if result.uncertain:
            return ActionReply("uncertain", kind="transport", message="poll")
        return ActionReply("rejected", kind="rate_limited" if result.retryable
                           else "send_failed", message="poll refused")
    message_id = str(result.platform_message_id or "")
    if message_id:
        obs = own_poll(body, target=target, message_id=message_id, question=question,
                       options=options, multiple=multiple, account_key=bridge._account_key,
                       own_id=bridge.self_id)
        try:
            async with bridge._capture_lock:
                with bt.producer_span("discord", kind="poll") as carrier:
                    await bridge._emit_observation(
                        obs, upstream=f"own_poll:{message_id}", trace=dict(carrier))
        except Exception:
            log.exception("own poll capture failed (id=%s)", message_id)
    return ActionReply("confirmed", platform_ref=message_id or None,
                       platform_ms=result.timestamp,
                       platform_refs=(message_id,) if message_id else ())


def own_poll(body: Mapping[str, Any], *, target: ConversationTarget, message_id: str,
             question: str, options: list[str], multiple: bool, account_key: str,
             own_id: str) -> Observation:
    """Her poll as `parse_discord_poll_definition` reads anyone else's, in the parent room."""
    answers = (body.get("poll") or {}).get("answers") or ()
    ids = [str((a or {}).get("answer_id") or "") for a in answers]
    if len(ids) != len(options) or not all(ids):
        ids = [str(i) for i in range(1, len(options) + 1)]  # Discord numbers answers from 1
    expiry = (body.get("poll") or {}).get("expiry")
    try:
        close_ms = int(datetime.fromisoformat(expiry).timestamp() * 1000) if expiry else None
    except (TypeError, ValueError):
        close_ms = None
    return Observation(
        object_kind="poll",
        scope=SourceScope(platform="discord", account_key=account_key,
                          conversation_id=target.conversation_id),
        object_ref=f"poll:{message_id}", operation="create",
        payload=PollPayload(question=question, options=tuple(zip(ids, options, strict=True)),
                            multi_select=multiple, anonymous=False, state="open",
                            close_ms=close_ms, parent_ref=f"msg:{message_id}"),
        target=EditTarget(message_id=message_id),
        actor_id=own_id, actor_status="known" if own_id else "not_supplied",
        occurred_ms=timestamp_ms(int(message_id)) if message_id.isdigit() else None,
        time_quality="upstream" if message_id.isdigit() else "unknown")
