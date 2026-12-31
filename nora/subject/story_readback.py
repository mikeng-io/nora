"""What stands in the database after a part of an invented story: that it is what was played, that
nothing in it is of a later time, and what Nora did in it."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.media import without_media_markers
from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.subject.eval_evidence import EvidenceError
from nora.subject.story import Event, Story, given
from nora.subject.story_unit import address, body, voice_bytes

#: The columns that say when something was seen, said, written or done. A plan's own time, the end
#: of what holds and the queue's times may lie ahead.
_STAMPS = ("asserted_at", "recorded_at", "tombstoned_at", "claimed", "settled", "ts", "at_ms",
           "as_of_ms", "through_ms")
_WRITTEN = {"sent": MESSAGES, "plans": INTENTION, "notes": CLAIM}


@dataclass(frozen=True, slots=True)
class Called:
    """A reply as the event it is, and the message of Nora's that calls it forth."""

    event: Event
    to_ms: int
    to_text: str


async def called_forth(
    engine: AsyncEngine, story: Story, *, since_ms: int, until_ms: int,
) -> tuple[Called, ...]:
    """The replies due in `[since, until)` to what Nora really sent, by their times. The first
    message that fits calls one forth, so one record always gives the same, each once."""
    if not story.replies:
        return ()
    m = MESSAGES.c
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(m.platform, m.conversation_id, m.ts, m.body).where(
            m.is_nora == 1, m.delivery_status == "sent", m.body.is_not(None),
        ).order_by(m.ts, m.id))).all()
    where = {address(story, room): room.key for room in story.rooms.values()}
    due = []
    for reply in story.replies:
        fits = (row for row in rows
                if where.get((row.platform, row.conversation_id)) == reply.room
                and reply.answers(row.body, row.ts))
        if (to := next(fits, None)) is not None:
            due.append((int(to.ts) + reply.after_ms, reply, to))
    taken = {(event.room, event.stamp_ms) for event in story.said}
    called = []
    for stamp, reply, to in sorted(due, key=lambda one: one[0]):
        while (reply.room, stamp) in taken:  # as for two events of one second
            stamp += 1
        taken.add((reply.room, stamp))
        called.append(Called(Event(
            reply.id, datetime.fromtimestamp(stamp / 1000, UTC), "message", reply.who, stamp,
            room=reply.room, text=reply.text), int(to.ts), to.body))
    return tuple(sorted((one for one in called if since_ms <= one.event.stamp_ms < until_ms),
                        key=lambda one: one.event.stamp_ms))


async def require_as_played(engine: AsyncEngine, story: Story, until_ms: int) -> None:
    """Nora has on record what was said before then: all of it and each reply that was due, in
    order, each by who said it and in those words, with the words of the voice messages and what
    the pictures show."""
    replies = await called_forth(engine, story, since_ms=0, until_ms=until_ms)
    said = (*story.said, *(one.event for one in replies))
    m, held = MESSAGES.c, MEDIA_OBJECTS.c
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            m.ts, m.platform, m.conversation_id, m.person_id, m.body, m.media_json,
        ).where(m.is_nora == 0).order_by(m.ts, m.platform, m.conversation_id))).all()
        media = {row.sha256: row for row in await conn.execute(
            sa.select(held.sha256, held.title, held.description, held.content))}
    where = {room.key: address(story, room) for room in story.rooms.values()}
    played = sorted(((event.stamp_ms, *where[given(event.room)], event.who, event)
                     for event in said if event.stamp_ms < until_ms),
                    key=lambda one: one[:3])
    if [tuple(row)[:3] for row in rows] != [one[:3] for one in played]:
        raise EvidenceError("story: what Nora has on record is not what was played")
    for row, (*_, who, event) in zip(rows, played, strict=True):
        if row.person_id != who:
            raise EvidenceError(f"story: {event.id} is on record as said by somebody else")
        kept = json.loads(row.media_json or "[]")
        # Her web app names a file that came with a message at the end of its text.
        words = without_media_markers(row.body, [file["sha256"] for file in kept])
        if (words or "") != body(event):
            raise EvidenceError(f"story: {event.id} is on record with other words")
        _require_media(event, kept, media)


def _require_media(
    event: Event, kept: list[Mapping[str, Any]], media: Mapping[Any, Any],
) -> None:
    if event.kind != "picture" and event.voice is None:
        return
    found = media.get(kept[0]["sha256"]) if len(kept) == 1 else None
    if event.voice is None:
        if found is None or not any((found.title, found.description, found.content)):
            raise EvidenceError(f"story: nobody looked at the picture of {event.id}")
    elif (found is None or found.content != event.voice
          or found.sha256 != hashlib.sha256(voice_bytes(event)).hexdigest()):
        raise EvidenceError(f"story: the voice of {event.id} was not heard as it was said")


async def require_nothing_later(engine: AsyncEngine, until: datetime) -> None:
    """A state that goes on from `until` holds nothing of a later time."""
    async with engine.connect() as conn:
        columns = (await conn.execute(sa.text(
            "SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c "
            "JOIN information_schema.tables t USING (table_schema, table_name) "
            "WHERE table_schema = 'public' AND t.table_type = 'BASE TABLE' "
            "AND c.column_name = ANY(:stamps) "
            "AND c.data_type IN ('bigint', 'timestamp with time zone')"),
            {"stamps": list(_STAMPS)})).all()
        ends = {"bigint": int(until.timestamp() * 1000), "timestamp with time zone": until}
        later = (await conn.scalars(sa.union_all(*(
            sa.select(sa.literal(f"{table}.{name}")).where(sa.exists(
                sa.select(sa.literal(1)).select_from(sa.table(table)).where(
                    sa.column(name) > ends[kind])))
            for table, name, kind in columns)))).all()
    if later:
        raise EvidenceError(
            f"story: something is of a time after the part's end: {', '.join(sorted(later))}")


async def written_ids(engine: AsyncEngine) -> dict[str, frozenset[Any]]:
    """What there is already of all that `what_she_did` tells."""
    async with engine.connect() as conn:
        return {name: frozenset(await conn.scalars(sa.select(table.c.id)))
                for name, table in _WRITTEN.items()}


async def what_she_did(
    engine: AsyncEngine, story: Story, before: Mapping[str, frozenset[Any]],
) -> dict[str, tuple[dict[str, Any], ...]]:
    """What Nora sent, planned and noted that was not there `before`."""
    rooms = {address(story, room): room.key for room in story.rooms.values()}
    m = MESSAGES.c
    async with engine.connect() as conn:
        sent = (await conn.execute(sa.select(
            m.id, m.platform, m.conversation_id, m.ts, m.body, m.delivery_status,
        ).where(m.is_nora == 1).order_by(m.ts, m.id))).all()
        return {
            "sent": tuple({
                "room": rooms.get((row.platform, row.conversation_id), "elsewhere"),
                "at_ms": int(row.ts), "text": row.body, "delivery": row.delivery_status,
            } for row in sent if row.id not in before["sent"]),
            **{name: await _rows(conn, _WRITTEN[name], before[name])
               for name in ("plans", "notes")},
        }


async def _rows(
    conn: AsyncConnection, table: sa.Table, before: frozenset[Any],
) -> tuple[dict[str, Any], ...]:
    """The new rows of one kind of the graph, without what is empty."""
    kept = sa.func.jsonb_strip_nulls(sa.func.to_jsonb(sa.literal_column(f'"{table.name}"')))
    rows = await conn.execute(sa.select(table.c.id, kept.label("row")).select_from(table).order_by(
        table.c.asserted_at, table.c.id))
    return tuple({"row": row.row} for row in rows if row.id not in before)
