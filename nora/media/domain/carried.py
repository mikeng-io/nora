"""Whether a message still carries a file after its sender edited it."""

from __future__ import annotations

import json

#: Where an edit changes the words alone and every file stays, whatever its envelope names: what
#: Signal's own apps do with one, and all that WhatsApp and Instagram let a sender edit.
_FILES_STAY = frozenset({"signal", "whatsapp", "instagram"})


def _ids(raw_json: str | None) -> tuple[str, ...] | None:
    """The platform's ids of what a stored message carried, in its order; None when unsaid."""
    try:
        raw = json.loads(raw_json or "null")
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    listed, stickers = raw.get("attachment_ids"), raw.get("sticker_ids") or []
    if not isinstance(listed, list) or not isinstance(stickers, list):
        return None
    ids = (*listed, *stickers)
    return None if any(one is None for one in ids) else tuple(map(str, ids))


def still_carried(
    platform: str, original: str | None, edit: str | None, *, held: int, position: int,
) -> bool | None:
    """Whether the file at `position` of the `held` ones is still in the message after its newest
    edit; None when the two envelopes cannot settle it, and then it is not shown either."""
    if platform in _FILES_STAY:
        return True
    now = _ids(edit)
    if now is None:
        return None
    before = _ids(original)
    if before is not None and len(before) < held:
        before = None  # It does not say all that was held.
    if before is not None and set(before) <= set(now):
        return True
    if before is not None and len(before) == held:
        return before[position - 1] in now
    return None if now else False  # A file that was not held leaves the places in doubt.
