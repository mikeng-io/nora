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

#: The two endings this stage can decide by itself; `None` means «go on».
EditTargetEnding = Literal["edit_orphaned", "edit_refused", "edit_stale"]


@dataclass(frozen=True)
class EditTargetResult:
    """`ending` None: fold onto `original`, which is then always set.
    `ending` set: stop there."""

    message: NormalizedMessage
    original: EditedMessage | None
    ending: EditTargetEnding | None


async def run(
    *, message: NormalizedMessage, target: EditTarget, audit: RecordStore,
    access: IdentityAccess, metrics: Any,
) -> EditTargetResult:
    """`target` is `message.edit_of`, passed on its own so its presence is a
    type rather than a runtime check."""
    if message.timestamp <= 0:
        # Zero means the platform omitted edit time. Use arrival time because zero hides the marker
        # and loses to every other edit.
        message = dataclasses.replace(message, timestamp=int(time.time() * 1000))
    try:
        original = await audit.find_edited(
            conversation_id=message.conversation_id, target=target,
            sender_id=message.sender_id,
        )
    except Exception:
        log.exception("edit target lookup failed; dropping the edit")
        metrics.inc("nora_errors_total", stage="edit_target", platform=message.platform)
        return EditTargetResult(message=message, original=None, ending="edit_orphaned")

    if original is None or original.hidden:
        return EditTargetResult(message=message, original=None, ending="edit_orphaned")

    if original.is_nora or not await _same_author(message, original, access):
        return EditTargetResult(message=message, original=original, ending="edit_refused")

    if _is_stale(message, target, original):
        return EditTargetResult(message=message, original=original, ending="edit_stale")

    if not message.sender_id:
        message = dataclasses.replace(message, sender_id=original.sender_id)
    if not target.mentions_known:
        # Use original mentions for gating only. Keep the edit unknown so later comparisons cannot
        # treat guessed mentions as observed.
        message = dataclasses.replace(message, mentions=original.mentions or frozenset())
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


async def _same_author(
    message: NormalizedMessage, original: EditedMessage, access: IdentityAccess,
) -> bool:
    """Require matching account or canonical person when an editor is supplied."""
    if not message.sender_id or message.sender_id == original.sender_id:
        return True
    editor = await access.resolve_account(message.platform, message.sender_id)
    if editor is None or original.person_id is None:
        return False
    # A publication hold makes either side's canonical answer unreliable —
    # refuse rather than compare against a mid-merge id.
    if await access.identity_held(editor.person_id) or await access.identity_held(
        original.person_id
    ):
        return False
    editor_person = await access.canonical_person(editor.person_id)
    return (
        editor_person is not None
        and editor_person == await access.canonical_person(original.person_id)
    )
