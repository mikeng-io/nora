"""Attach reactions and withdrawals to existing messages without starting a turn. For Signal
timestamp ties prefer the target author over the reactor. Reject mismatched authors on author-only
deletes to prevent forgery. Leave unknown actors empty. Withdrawal hides the target from future
transcripts and memory feeds without revisiting derived data. A touch of an unrecorded message is
dropped. A failed read or write ends as `audit_refused`. Both are counted, never raised."""

from __future__ import annotations

import dataclasses
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from nora.access import IdentityAccess
from nora.domain.models import EditedMessage, NormalizedMessage, Touch
from nora.domain.ports import RecordStore
from nora.ingest.stages.edit_target import same_author

log = logging.getLogger("nora.ingest.touch")

TouchEnding = Literal[
    "reaction_recorded", "reaction_orphaned",
    "delete_recorded", "delete_orphaned", "delete_refused",
    "sender_unavailable", "audit_refused",
]

#: Platforms where only a message's author can delete it for everyone, so a
#: delete naming someone else's message is not a member's action.
_AUTHOR_ONLY_DELETES: frozenset[str] = frozenset({"signal"})


@dataclass(frozen=True)
class TouchResult:
    """`row_id` set only when the touch was recorded; `target` whenever it
    was found."""

    ending: TouchEnding
    message: NormalizedMessage
    target: EditedMessage | None = None
    row_id: int | None = None
    person_id: str | None = None


async def run(
    *, message: NormalizedMessage, touch: Touch, record_store: RecordStore,
    access: IdentityAccess, metrics: Any,
) -> TouchResult:
    """`touch` is `message.touch`, passed on its own so its presence is a
    type rather than a runtime check."""
    orphaned: TouchEnding = (
        "reaction_orphaned" if touch.kind == "reaction" else "delete_orphaned"
    )
    if message.timestamp <= 0:
        # A platform that gives no time for the touch: stamped on ARRIVAL,
        # seconds late, never wrong in kind (the edit path's fallback).
        message = dataclasses.replace(message, timestamp=int(time.time() * 1000))
    try:
        target = await record_store.find_edited(
            conversation_id=message.conversation_id, target=touch.target,
            sender_id=touch.target_author or message.sender_id,
        )
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("%s target lookup failed: %s", touch.kind, type(exc).__name__)
        metrics.inc("nora_errors_total", stage="touch_target", platform=message.platform)
        return TouchResult(ending="audit_refused", message=message)
    if target is None:
        return TouchResult(ending=orphaned, message=message)

    author_only = touch.kind == "delete" and message.platform in _AUTHOR_ONLY_DELETES
    try:
        person = (
            await access.resolve_ref(message.platform, message.sender_id)
            if message.sender_id else None
        )
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("%s actor lookup failed: %s", touch.kind, type(exc).__name__)
        metrics.inc("nora_errors_total", stage="touch_identity", platform=message.platform)
        # Only a withdrawal turns on who sent it, so only it waits; the rest retry and give up.
        return TouchResult(ending="sender_unavailable" if author_only else "audit_refused",
                           message=message, target=target)
    person_id = person.person_id if person is not None else None
    if author_only:
        match = await same_author(
            platform=message.platform, sender_id=message.sender_id, original=target,
            access=access, allow_missing_sender=False,
            actor_person_id=person_id, actor_resolved=True,
        )
        if match == "unavailable":
            return TouchResult(ending="sender_unavailable", message=message, target=target)
        if match != "same":
            return TouchResult(ending="delete_refused", message=message, target=target)
    try:
        if touch.kind == "reaction":
            row_id = await record_store.append_reaction(
                message_id=target.id, message=message, person_id=person_id,
            )
        else:
            row_id = await record_store.append_delete(
                message_id=target.id, message=message, person_id=person_id,
            )
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("%s append failed: %s", touch.kind, type(exc).__name__)
        metrics.inc("nora_errors_total", stage="touch_record", platform=message.platform)
        return TouchResult(ending="audit_refused", message=message, target=target)
    if touch.kind == "delete":
        try:
            await record_store.hide_message(message_id=target.id, now_ms=int(time.time() * 1000))
        except Exception:
            # The record above is written; the message stays visible until the next
            # delete event for it. Counted, never raised (the listener's await path).
            log.exception("hiding message %d failed", target.id)
            metrics.inc("nora_errors_total", stage="touch_hide", platform=message.platform)
    return TouchResult(
        ending="reaction_recorded" if touch.kind == "reaction" else "delete_recorded",
        message=message, target=target, row_id=row_id, person_id=person_id,
    )
