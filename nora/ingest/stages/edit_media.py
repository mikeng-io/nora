"""Reuse held attachment handles because edits cannot add new media."""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable

from nora.domain.media import (
    blobs_from_media_json,
    body_with_handles,
    label_for,
    placeholders_in,
    render_placeholder,
)
from nora.domain.models import EditedMessage, NormalizedMessage


async def run(
    *, message: NormalizedMessage, original: EditedMessage,
    custody: Callable[[NormalizedMessage], Awaitable[NormalizedMessage]],
) -> NormalizedMessage:
    if not message.media:
        return message
    held = blobs_from_media_json(original.media_json)
    # Use positions only when every original attachment was held. Missing blobs collapse the index
    # and could assign a neighbor's handle.
    labels = tuple(label_for(ref) for ref in message.media)
    first = original.first_body or ""
    placed = placeholders_in(first)          # the placeholders that carry a handle
    gap = any(render_placeholder(label) in first for label in set(labels))
    if len(held) != len(message.media) or len(placed) != len(held) or gap:
        return await custody(message)
    return dataclasses.replace(
        message,
        body=body_with_handles(message.body, labels, tuple(b.handle for b in held)),
        media_blobs=held,
    )
