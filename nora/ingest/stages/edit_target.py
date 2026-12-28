"""Resolve and verify the original before writing. Never revive missing or withdrawn messages as
fresh turns. Require matching platform or canonical identity when a sender is supplied to prevent
forged edits. Count lookup failures separately from missing targets."""

from __future__ import annotations

import dataclasses
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from nora.access import IdentityAccess
from nora.domain.models import EditedMessage, EditTarget, NormalizedMessage
from nora.domain.ports import RecordStore

log = logging.getLogger("nora.ingest.edit_target")

#: The endings this stage can decide by itself; `None` means «go on».
EditTargetEnding = Literal[
    "edit_orphaned", "edit_refused", "edit_stale", "sender_unavailable", "audit_refused",
]
AuthorMatch = Literal["same", "different", "unavailable"]


@dataclass(frozen=True)
class EditTargetResult:
    """`ending` None: fold onto `original`, which is then always set.
    `ending` set: stop there."""

    message: NormalizedMessage
    original: EditedMessage | None
    ending: EditTargetEnding | None


async def run(
    *, message: NormalizedMessage, target: EditTarget, record_store: RecordStore,
    access: IdentityAccess, metrics: Any,
) -> EditTargetResult:
    """`target` is `message.edit_of`, passed on its own so its presence is a
    type rather than a runtime check."""
    if message.timestamp <= 0:
        # Zero means the platform omitted edit time. Use arrival time because zero hides the marker
        # and loses to every other edit.
        message = dataclasses.replace(message, timestamp=int(time.time() * 1000))
    try:
        original = await record_store.find_edited(
            conversation_id=message.conversation_id, target=target,
            sender_id=message.sender_id,
        )
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("edit target lookup failed: %s", type(exc).__name__)
        metrics.inc("nora_errors_total", stage="edit_target", platform=message.platform)
        return EditTargetResult(message=message, original=None, ending="audit_refused")

    if original is None or original.hidden:
        return EditTargetResult(message=message, original=None, ending="edit_orphaned")

    if original.is_nora:
        return EditTargetResult(message=message, original=original, ending="edit_refused")

    match = await same_author(
        platform=message.platform, sender_id=message.sender_id, original=original,
        access=access, allow_missing_sender=True,
    )
    if match == "unavailable":
        # An older revision changes nothing whoever wrote it, so it never holds the room up.
        stale = _is_stale(message, target, original)
        return EditTargetResult(message=message, original=original,
                                ending="edit_stale" if stale else "sender_unavailable")
    if match != "same":
        return EditTargetResult(message=message, original=original, ending="edit_refused")

    if _is_stale(message, target, original):
        return EditTargetResult(message=message, original=original, ending="edit_stale")

    if not message.sender_id:
        message = dataclasses.replace(message, sender_id=original.sender_id)
    if not target.mentions_known:
        # Use original mentions for gating only. Keep the edit unknown so later comparisons cannot
        # treat guessed mentions as observed.
        message = dataclasses.replace(
            message, mentions=original.mentions or frozenset(),
            tags_everyone=bool(original.tags_everyone),
        )
    return EditTargetResult(message=message, original=original, ending=None)


def _is_stale(
    message: NormalizedMessage, target: EditTarget, original: EditedMessage,
) -> bool:
    """Reject repeats first. Only a Signal successor may beat the maximum clock despite skew."""
    if message.timestamp in original.edit_timestamps:
        # Already on record: a redelivery. Checked FIRST, because the waiver
        # below must never re-admit an edit Nora already holds.
        return True
    if not original.edit_timestamps or message.timestamp >= max(original.edit_timestamps):
        return False
    return not (target.sent_ts is not None and target.sent_ts == original.edited_ts)


async def same_author(
    *,
    platform: str,
    sender_id: str,
    original: EditedMessage,
    access: IdentityAccess,
    allow_missing_sender: bool = False,
    actor_person_id: str | None = None,
    actor_resolved: bool = False,
) -> AuthorMatch:
    """Compare actor and target authorship, keeping unavailable identity apart from a mismatch."""
    if not sender_id:
        return "same" if allow_missing_sender else "different"
    if sender_id == original.sender_id:
        return "same"
    try:
        if not actor_resolved:
            actor = await access.resolve_account(platform, sender_id)
            actor_person_id = actor.person_id if actor is not None else None
        if actor_person_id is None or original.person_id is None:
            return "different"
        # A publication hold makes either side's canonical answer unreliable —
        # wait rather than refuse against a mid-merge id.
        if await access.identity_held(actor_person_id) or await access.identity_held(
            original.person_id
        ):
            return "unavailable"
        actor_canonical = await access.canonical_person(actor_person_id)
        original_canonical = await access.canonical_person(original.person_id)
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("author identity check unavailable: %s", type(exc).__name__)
        return "unavailable"
    if actor_canonical is not None and actor_canonical == original_canonical:
        return "same"
    return "different"
