"""What the messages of a member read were sent with, and what each picture of them shows. The
picture is a row of its own, so it is opened and admitted like any other."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import TypeVar

from nora.domain.media import parse_media_type
from nora.domain.sent import SentKind, SentThing, words_and_sent
from nora.memory.app.api_reads import Unsettled
from nora.memory.app.member_reads import raw_text
from nora.memory.domain.query_engine import (
    GraphReadResult,
    GraphRow,
    MemberGraphRead,
)

T = TypeVar("T")
#: What is shown as a picture; a sticker is not.
PICTURES: frozenset[SentKind] = frozenset({"image", "gif", "video"})
Sent = Mapping[str, tuple[SentThing, ...]]


def said_in(row: GraphRow) -> str | None:
    """The words of a message, without what stands in them for what it was sent with."""
    raw = raw_text(row)
    return (words_and_sent(raw)[0] or None) if raw else None


def carried_by(row: GraphRow) -> tuple[SentThing, ...]:
    """What a message says it was sent with, as far as its own row tells."""
    raw = raw_text(row) if row.source == "messages" else None
    return words_and_sent(raw)[1] if raw else ()


async def sent_with(read: MemberGraphRead, rows: Iterable[GraphRow]) -> Sent:
    """Of each message what it was sent with, and of each picture what it is, by the row's id.
    What a picture shows is missing where its row may not be read now."""
    pictures = {row.graph_id: row for row in rows if row.source == "media_item"}
    messages = {row.graph_id: (_native(row, "id"), things) for row in rows
                if (things := carried_by(row))}
    asked = {native for native, things in messages.values() if any(t.handle for t in things)}
    asked |= {_native(row, "message_id") for row in pictures.values()}
    natives = tuple(sorted(native for native in asked if native is not None))
    held = _settled(await read.message_media(natives)) if natives else ()
    # Those of a message already open are not read again.
    others = tuple(sorted({one.graph_id for one in held
                           if one.message in {native for native, _ in messages.values()}}
                          - pictures.keys()))
    opened = _settled(await read.open_rows(others)) if others else ()
    shows = {row.graph_id: row for row in (*opened, *pictures.values())}
    at = {(one.message, one.handle): shows.get(one.graph_id) for one in held}
    sent = {key: tuple(
        replace(thing, description=_shown(at.get((native, thing.handle))) or thing.description,
                carrier=key)
        if native is not None and thing.handle else thing for thing in things)
        for key, (native, things) in messages.items()}
    marked = {one.graph_id: one for one in held}
    for key, row in pictures.items():
        one = marked.get(key)
        sent[key] = (SentThing(
            one.kind if one and one.kind else _kind_of(row), _shown(row),
            one.handle if one else "", one.carrier if one else ""),)
    return sent


async def one_picture(
    read: MemberGraphRead, rows: Mapping[str, Iterable[GraphRow]],
) -> dict[str, SentThing]:
    """By each key the picture or film of the first of its `rows` that came with one; the rows
    need no content."""
    asked = {row.graph_id for said in rows.values() for row in said
             if row.source in ("messages", "media_item")}
    held = _settled(await read.message_media(graph_ids=tuple(sorted(asked)))) if asked else ()
    pictures: dict[str, SentThing] = {}
    for one in held:
        if one.kind is None or one.kind in PICTURES:
            thing = SentThing(one.kind or "image", None, one.handle, one.carrier)
            for key in (one.graph_id, one.carrier):
                pictures.setdefault(key, thing)
    found = {key: next((pictures[row.graph_id] for row in said if row.graph_id in pictures), None)
             for key, said in rows.items()}
    return {key: thing for key, thing in found.items() if thing is not None}


def _settled(found: GraphReadResult[T]) -> tuple[T, ...]:
    if found.status == "unavailable" and not found.rows_withheld:
        raise Unsettled
    return found.values


def screened(
    things: Iterable[SentThing], safe: Callable[[str], str | None],
) -> tuple[SentThing, ...]:
    """`things` as they may be told: a description the screen refuses is none."""
    return tuple(replace(
        thing, description=safe(thing.description) if thing.description else None,
    ) for thing in things)


def _native(row: GraphRow, name: str) -> int | None:
    value = (row.image or {}).get(name)
    return value if isinstance(value, int) else None


def _shown(row: GraphRow | None) -> str | None:
    value = (row.image or {}).get("description") if row is not None else None
    return value if isinstance(value, str) and value.strip() else None


def _kind_of(row: GraphRow) -> SentKind:
    kind = parse_media_type(str((row.image or {}).get("media_type") or ""))[0]
    return "video" if kind == "video" else "image"
