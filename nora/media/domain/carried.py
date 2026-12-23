"""Whether a message still carries a file after its sender edited it, from the stored envelopes."""

from __future__ import annotations

import json
from typing import Any


def _part(value: Any, *path: str) -> Any:
    for name in path:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _ids(raw_json: str | None) -> tuple[str, ...] | None:
    """The platform's ids of what an envelope carried, in its order; None when it does not say."""
    try:
        raw = json.loads(raw_json or "null")
    except ValueError:
        return None
    listed, stickers = _part(raw, "attachment_ids"), _part(raw, "sticker_ids") or []
    if not isinstance(listed, list) or not isinstance(stickers, list):
        # signal-cli's, over its socket or over HTTP. It names no list when there is nothing in it.
        params = _part(raw, "params")
        envelope = (_part(params, "result", "envelope") or _part(params, "envelope")
                    or _part(raw, "envelope"))
        data = _part(envelope, "dataMessage") or _part(envelope, "editMessage", "dataMessage")
        sent = _part(data, "attachments")
        if not isinstance(sent, list) or not sent or _part(data, "sticker") is not None:
            return None
        listed, stickers = [_part(one, "id") for one in sent], []
    ids = (*listed, *stickers)
    return None if any(one is None for one in ids) else tuple(map(str, ids))


def still_carried(
    original: str | None, edit: str | None, *, held: int, position: int,
) -> bool | None:
    """Whether the file at `position` of the `held` ones is still in the message after its newest
    edit; None when the two envelopes cannot settle it, and then it is not shown either."""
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
