"""What a thread comes from, as something to read: single messages and pictures and Nora's own
beliefs, never a whole stretch of talk or a row without words."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime

from nora.domain.sent import SentThing
from nora.memory.app.member_reads import NORA, Walk
from nora.memory.app.sent_things import carried_by, one_picture
from nora.memory.app.thread_shape import linked
from nora.memory.domain.query_engine import GraphRow, ReadProjection
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead

#: What a thread may show of a row it reaches: never a pass's output, act or deed item.
_SHOWN = frozenset({"claim", "messages", "graph_exchange", "intention"})
_RAW_WORDS = frozenset({"messages", "graph_exchange", "media_item"})
#: The most rows one thread shows, the newest first.
MOST = 60
_OLDEST = datetime.min.replace(tzinfo=UTC)


def _newest(row: GraphRow) -> tuple[datetime, str]:
    return row.event_time or row.asserted_at or _OLDEST, row.graph_id


def shows(read: MemberRead, row: GraphRow, also: Collection[str] = ()) -> bool:
    """A reached row a thread may show: no pass output, and a direct room's words stay in it."""
    if (row.source not in _SHOWN and row.source not in also) or row.deleted_source or (
            row.unavailable):
        return False
    return not (row.source in _RAW_WORDS and read.from_direct_room(row))


async def evidence_of(
    read: MemberRead, walk: Walk, ids: Collection[str], reached: Mapping[str, GraphRow],
) -> tuple[GraphRow, ...]:
    """What the rows `ids` of a thread show: each message of a stretch of talk by itself, and a
    picture until its message was taken back."""
    rows = {key: reached[key] for key in ids if key in reached}
    talks = [key for key, row in rows.items() if row.source == "graph_exchange"]
    said = {edge.target for edge in (await linked(read, walk, talks, ("cites",)))[0]
            if edge.source in rows} - rows.keys() if talks else set()
    if said:
        opened = walk.take(await read.open_rows(tuple(sorted(said))))
        rows |= {row.graph_id: row for row in opened}
    pictures = {row.graph_id: native for row in rows.values() if row.source == "media_item"
                and isinstance(native := (row.image or {}).get("message_id"), int)}
    there = {native for native, _, gone, _ in walk.take(
        await read.holding_messages(tuple(sorted(set(pictures.values())))))
        if not gone} if pictures else set()
    # A message that is there itself says what it was sent with.
    told = {(row.image or {}).get("id") for row in rows.values() if row.source == "messages"
            and shows(read, row) and carried_by(row)}
    kept = [row for row in rows.values() if row.source != "graph_exchange"
            and shows(read, row, ("media_item",))
            and (row.source != "media_item" or (
                pictures.get(row.graph_id) in there - told))]
    kept.sort(key=_newest, reverse=True)
    return tuple(kept[:MOST])


async def one_picture_each(
    read: MemberRead, cited: Mapping[str, Collection[GraphRow]],
) -> dict[str, SentThing]:
    """By thread the newest picture among what the rows it cites came with, for a list. It walks
    by itself: where a bound cuts it a thread has none, and the list is no less complete."""
    walk = Walk()
    talks = {row.graph_id for rows in cited.values() for row in rows
             if row.source == "graph_exchange"}
    said: dict[str, set[str]] = {}
    for edge in (await linked(read, walk, sorted(talks), ("cites",)))[0] if talks else ():
        said.setdefault(edge.source, set()).add(edge.target)
    keys = tuple(sorted(set().union(*said.values()))) if said else ()
    opened = {row.graph_id: row for row in walk.take(
        await read.open_rows(keys, projection="structure"))} if keys else {}
    rows = {}
    for thread, direct in cited.items():
        reached = {row.graph_id: row for row in direct}
        for talk in reached.keys() & said.keys():
            reached |= {key: opened[key] for key in said[talk] if key in opened}
        rows[thread] = sorted(
            (row for row in reached.values() if shows(read, row, ("media_item",))),
            key=_newest, reverse=True)
    return await one_picture(read, rows)


async def closers_of(
    read: MemberRead, walk: Walk, ended: list[GraphRow], projection: ReadProjection,
) -> dict[str, GraphRow]:
    """What closed each of `ended`, by its id."""
    if not ended:
        return {}
    edges, _ = await read.edge_batch(tuple(row.graph_id for row in ended), ("closed_by",))
    by = {edge.source: edge.target for edge in (row.edge for row in walk.take(edges))
          if edge is not None and edge.type == "closed_by"}
    rows = {row.graph_id: row for row in walk.take(
        await read.open_rows(tuple(by.values()), projection=projection))}
    return {source: rows[target] for source, target in by.items() if target in rows}


def form_of(row: GraphRow) -> str | None:
    """One word for what it is: `message`, `media`, a claim's part, or `intention`."""
    if row.kind == "claim":
        return row.part
    return {"messages": "message", "media_item": "media", "intention": "intention"}.get(row.source)


def author_of(row: GraphRow) -> str | None:
    """Who said or sent it: a person's id, `nora`, or None for nobody that is told."""
    image = row.image or {}
    if row.source == "messages":
        said = NORA if image.get("is_nora") else image.get("person_id")
        return said if isinstance(said, str) else None
    listed = image.get("identities") if row.source == "media_item" else None
    # A picture is written with its message's author as its one identity.
    return listed[0] if isinstance(listed, list | tuple) and len(listed) == 1 else None
