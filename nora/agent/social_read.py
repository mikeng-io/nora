"""Omit absent social counts because missing evidence cannot establish zero. Count clipped carousel
readings in more_seen so a bounded answer never implies full coverage. A location tag shows only
where whoever is here may be told where its author was; an item whose text carries an identifier is
withheld whole."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from nora.agent.egress import scan_identifiers, scan_reply
from nora.domain.clearance import Clearance
from nora.domain.lineage import PRESENCE, LineageEntry
from nora.domain.memory_index import social_label
from nora.domain.prompt import age, stamp
from nora.domain.social_stream import Reading, RecordedCounts, RecordedItem

__all__ = [
    "SOCIAL_ITEM_CHARS", "SOCIAL_READ_CHARS", "SOCIAL_READ_MAX", "counts_line",
    "location_shown", "render_items",
]

#: The most items one call returns, newest first.
SOCIAL_READ_MAX = 20
#: The most characters of caption, readings, location and counts one call
#: returns.
SOCIAL_READ_CHARS = 6000
#: The most characters of one item's caption, readings, location and counts.
SOCIAL_ITEM_CHARS = SOCIAL_READ_CHARS // 2
#: The most characters of any one caption or reading.
_FIELD_CHARS = 800


def location_shown(person_id: str, clearance: Clearance) -> bool | None:
    """Whether whoever is here may be told where `person_id` was; None where nobody could look."""
    if clearance.locates((person_id,)):
        return True
    told = [LineageEntry(PRESENCE, person_id).to_json()]
    unread = clearance.unread or clearance.unsure(told, origin=None, source="social_item")
    return None if unread else False


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _cut(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _FIELD_CHARS else text[:_FIELD_CHARS].rstrip() + "…"


def _reading_text(reading: Reading, *, clip: bool = False) -> str:
    body = "\n".join(part for part in (reading.title, reading.description) if part)
    return "\n".join(part for part in (_cut(body) if clip else body, reading.caveat) if part)


def _counted(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def counts_line(counts: RecordedCounts | None, now: datetime) -> str:
    """An item's latest counts as one line with when they were read, "" when
    it was never counted or its latest row carries nothing to say. A count
    the read did not carry is left out: unknown is never 0."""
    if counts is None:
        return ""
    parts = []
    if counts.likes_hidden:
        parts.append("likes hidden by the author")
    elif counts.likes is not None:
        parts.append(_counted(counts.likes, "like"))
    if counts.comments is not None:
        parts.append(_counted(counts.comments, "comment"))
    if counts.reposts is not None:
        parts.append(_counted(counts.reposts, "repost"))
    if not parts:
        return ""
    return f"{', '.join(parts)}, read {age(_ms(counts.read_at), now)}"


def _fit(readings: list[str], room: int) -> tuple[list[str], int]:
    """Keep carousel order and count omitted readings within the character budget."""
    kept: list[str] = []
    for r in readings:
        if len(r) > room:
            break
        kept.append(r)
        room -= len(r)
    return kept, len(readings) - len(kept)


def render_items(
    items: Sequence[RecordedItem], *, by: str, place: bool | None, now: datetime,
    max_chars: int = SOCIAL_READ_CHARS,
    content_checks: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """Return ordered readings with separate counts for identifier exclusions and size cuts.
    `place` is None where nobody could tell whether a location may be shown."""
    shown: list[dict[str, Any]] = []
    withheld = cut = 0
    spent = 0
    for it in items:
        caption = _cut(it.caption) if it.caption and it.caption.strip() else ""
        # Screened whole, before the cut: an identifier straddling the cut
        # would otherwise leave as a fragment the screen cannot recognise.
        if any(
            scan_identifiers(t, content_checks=content_checks) is not None
            for t in (it.caption or "", *(_reading_text(r) for r in it.perception))
        ):
            withheld += 1
            continue
        readings = [text for r in it.perception if (text := _reading_text(r, clip=True)).strip()]
        location = (it.location or "").strip() if place is not False else ""
        if location and scan_reply(location, content_checks=content_checks) is not None:
            location = ""
        elif location and place is None:
            location = "could not check"
        counts = counts_line(it.counts, now)
        readings, more_seen = _fit(
            readings, SOCIAL_ITEM_CHARS - len(caption) - len(location) - len(counts),
        )
        size = len(caption) + sum(len(r) for r in readings) + len(location) + len(counts)
        # Newest first, so once one item does not fit every older one is cut
        # too: an answer with a gap in its middle would read as complete.
        if cut or (shown and spent + size > max_chars):
            cut += 1
            continue
        spent += size
        item: dict[str, Any] = {
            "kind": social_label(it.network, it.kind, collab=it.collab),
            "by": by, "posted": stamp(_ms(it.taken_at), now),
        }
        if caption:
            item["caption"] = caption
        # What the media were read as; said, never left out, while unread.
        item["seen"] = readings or ("not shown" if more_seen else "not read yet")
        if more_seen:
            item["more_seen"] = more_seen
        if location:
            item["location"] = location
        if counts:
            item["counts"] = counts
        shown.append(item)
    return shown, withheld, cut
