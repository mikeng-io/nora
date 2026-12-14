"""Attach reactions and withdrawals to existing messages without starting a turn. For Signal
timestamp ties prefer the target author over the reactor. Reject mismatched authors on author-only
deletes to prevent forgery. Leave unknown actors empty. Withdrawal hides the target from future
transcripts and memory feeds without revisiting derived data. A touch of an unrecorded message or
a failed write is dropped and counted, never raised."""

from __future__ import annotations

import dataclasses
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from nora.access import IdentityAccess
from nora.domain.models import EditedMessage, NormalizedMessage, Touch
from nora.domain.ports import RecordStore

log = logging.getLogger("nora.ingest.touch")

TouchEnding = Literal[
    "reaction_recorded", "reaction_orphaned",
    "delete_recorded", "delete_orphaned", "delete_refused",
    "audit_refused",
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
    *, message: NormalizedMessage, touch: Touch, audit: RecordStore,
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
        target = await audit.find_edited(
            conversation_id=message.conversation_id, target=touch.target,
            sender_id=touch.target_author or message.sender_id,
        )
    except Exception:
        log.exception("%s target lookup failed; dropping it", touch.kind)
        metrics.inc("nora_errors_total", stage="touch_target", platform=message.platform)
        return TouchResult(ending=orphaned, message=message)
    if target is None:
        return TouchResult(ending=orphaned, message=message)

    person = (
        await access.resolve_ref(message.platform, message.sender_id)
        if message.sender_id else None
    )
    person_id = person.person_id if person is not None else None
    if (
        touch.kind == "delete" and message.platform in _AUTHOR_ONLY_DELETES
        and not await _same_author(message.sender_id, person_id, target, access)
    ):
        return TouchResult(ending="delete_refused", message=message, target=target)
    try:
        if touch.kind == "reaction":
            row_id = await audit.append_reaction(
                message_id=target.id, message=message, person_id=person_id,
            )
        else:
            row_id = await audit.append_delete(
                message_id=target.id, message=message, person_id=person_id,
            )
    except Exception:
        log.exception("%s append failed; dropping it", touch.kind)
        metrics.inc("nora_errors_total", stage="touch_record", platform=message.platform)
        return TouchResult(ending="audit_refused", message=message, target=target)
    if touch.kind == "delete":
        try:
            await audit.hide_message(message_id=target.id, now_ms=int(time.time() * 1000))
        except Exception:
            # The record above is written; the message stays visible until the next
            # delete event for it. Counted, never raised (the listener's await path).
            log.exception("hiding message %d failed", target.id)
            metrics.inc("nora_errors_total", stage="touch_hide", platform=message.platform)
    return TouchResult(
        ending="reaction_recorded" if touch.kind == "reaction" else "delete_recorded",
        message=message, target=target, row_id=row_id, person_id=person_id,
    )


async def _same_author(
    sender_id: str, person_id: str | None, target: EditedMessage,
    access: IdentityAccess,
) -> bool:
    """Accept a canonical match because Signal may use phone and ACI for one sender."""
    if sender_id and sender_id == target.sender_id:
        return True
    if person_id is None or target.person_id is None:
        return False
    if await access.identity_held(person_id) or await access.identity_held(
        target.person_id
    ):
        return False
    left = await access.canonical_person(person_id)
    return left is not None and left == await access.canonical_person(
        target.person_id
    )
