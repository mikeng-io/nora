"""The member's range over holdings: candidates by an indexed path, confirmed, then admitted.

Candidates of every kind come newest first from one ordered read per table and room the
viewer could be shown a row from, and one for roomless rows, merged in one statement; never a
list of rooms that sorts a room's history. Clearance is asked about each batch, so a
row the viewer may not see never takes a place on the page (cognition/query-engine.md «Cost»).
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.clearance import Clearance
from nora.domain.media import COVER_ROLE, HANDLE_CHARS
from nora.domain.sent import words_and_sent
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_time_schema import (
    HOLDING_ITEM_TABLES,
    holding_rows,
    row_key,
    row_time,
    shown_on_a_page,
)
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.adapters.query_engine_find import LARGER, SIZE, SPARE, TAKEN, find
from nora.memory.adapters.query_engine_ranges import never_sent
from nora.memory.adapters.query_engine_readable import readable, readable_by_room
from nora.memory.adapters.query_engine_rows import GraphReadError, media_reading
from nora.memory.adapters.query_engine_told import (
    NOTES,
    _stands,
    note_edges,
    says_something,
    told_rows,
)
from nora.memory.domain.holdings import (
    LINE_TYPES,
    LINES_EXAMINED_PER_ROW,
    LINES_PER_PAGE,
    LINES_PER_ROW,
    Window,
    sent_as,
)
from nora.memory.domain.query_engine import (
    GraphEdge,
    GraphReadResult,
    GraphRow,
    GraphStop,
    MessageMedia,
)

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

Key = tuple[datetime, str]
_T = TypeVar("_T")
#: What differs from one question to the next is bound: whose it is and in which unit too, so that
#: its text is written once for everybody and holds nothing of anybody.
_UNIT = sa.bindparam("holding_unit", type_=sa.Text)
_VIEWER_IDS = sa.bindparam("viewer_ids", type_=pg.ARRAY(sa.Text))
_SINCE, _UNTIL, _AFTER_AT = (sa.bindparam(name, type_=sa.DateTime(timezone=True))
                             for name in ("since", "until", "after_at"))
_AFTER_KEY = sa.bindparam("after_key", type_=sa.Text)
_CAP = sa.bindparam("cap", type_=sa.Integer)


def _paths(
    table: sa.Table, refs: Sequence[sa.BindParameter[str]], roomless: bool, follows: bool,
) -> list[sa.Select[Any]]:
    """One ordered read of `table` per room, and one for its roomless rows."""
    at, key, shown = row_time(table), row_key(table), holding_rows(table)
    extra: list[Any] = [] if table in (CLAIM, INTENTION) else [says_something(table)]
    if table is CLAIM:
        c = CLAIM.c
        # A retired fact, trait or guess is never sent, nor another person's.
        extra = [sa.or_(c.part == "situation", c.state != "retired"),
                 sa.or_(c.part == "situation", c.identities.contained_by(_VIEWER_IDS))]
    if table is MESSAGES:
        extra.append(sa.not_(never_sent(MESSAGES.c)))
    if follows:
        extra += [at <= _AFTER_AT, sa.or_(at < _AFTER_AT, key > _AFTER_KEY)]
    return [
        sa.select(key.label("id"), at.label("at"),
                  sa.literal_column(f"'{table.name}'", sa.Text).label("source"))
        .where(*there, shown, at > _SINCE, at <= _UNTIL, *extra)
        # The room is one value here; naming it keeps a roomless read in key order too.
        .order_by(table.c.origin_room, at.desc(), key).limit(TAKEN)
        for there in readable_by_room(table, _UNIT, refs, roomless)
    ]


def _room_key(index: int) -> str:
    return f"room_{index}"


@functools.lru_cache(maxsize=16)  # ponytail: up to 4 MB each, a few for each number of rooms
def _candidates(rooms: int, roomless: bool, follows: bool) -> sa.Select[Any] | None:
    # It has a part per room and table: writing it anew for every page cost as much as answering it.
    refs = tuple(sa.bindparam(_room_key(index), type_=sa.Text) for index in range(rooms))
    tables = (CLAIM, INTENTION, *(METADATA.tables[name] for name in HOLDING_ITEM_TABLES))
    paths = [path for table in tables
             for path in _paths(table, refs, roomless, follows)]
    if not paths:
        return None
    union = sa.union_all(*paths).subquery()
    return sa.select(union.c.id, union.c.at, union.c.source).order_by(
        union.c.at.desc(), union.c.id).offset(TAKEN - SIZE).limit(SIZE)


@functools.cache
def _facts() -> sa.Select[Any]:
    m = MESSAGES.c
    return sa.select(m.id, m.is_nora, sa.not_(_stands(m.id)), m.graph_id).where(
        m.unit == _UNIT, m.id == sa.any_(sa.bindparam("native_ids", type_=pg.ARRAY(sa.BigInteger))))


async def message_facts(
    conn: AsyncConnection, unit: str, native_ids: tuple[int, ...],
) -> dict[int, tuple[bool, bool, str | None]]:
    """Of each message `native_ids` names: whether it is Nora's, whether a removal of it
    stands, and its graph id, under which it is admitted like any row. Only ever asked about
    the messages of rows already admitted."""
    if not native_ids:
        return {}
    asked = {_UNIT.key: unit, "native_ids": list(native_ids)}
    return {key: (bool(nora), bool(gone), graph_id)
            for key, nora, gone, graph_id in await conn.execute(_facts(), asked)}


#: Of one picture: its message, its row, the handle and the words it is named in, and its carrier.
_CARRIED = (
    METADATA.tables["media_item"].c.message_id,
    METADATA.tables["media_item"].c.graph_id,
    sa.func.left(METADATA.tables["media_item"].c.sha256, HANDLE_CHARS).label("handle"),
    MESSAGES.c.body, MESSAGES.c.graph_id.label("carrier"))


def carried(row: Any) -> MessageMedia:
    return MessageMedia(row.message_id, row.graph_id, row.handle, next(
        (thing.kind for thing in words_and_sent(row.body or "")[1]
         if thing.handle == row.handle), None), row.carrier or "")


async def message_media(
    conn: AsyncConnection, unit: str, native_ids: tuple[int, ...],
) -> tuple[MessageMedia, ...]:
    """The live pictures and films of the messages `native_ids` names, each with what its
    message calls it. Of the message's own words nothing leaves here."""
    m, p = MESSAGES.c, METADATA.tables["media_item"].c
    found = await conn.execute(sa.select(*_CARRIED).join(
        MESSAGES, m.id == p.message_id).where(
        p.unit == unit, m.unit == unit, p.message_id.in_(native_ids), p.state == "live"))
    return tuple(carried(row) for row in found)


def newest_media(unit: str, graph_ids: tuple[str, ...]) -> sa.Select[Any]:
    """By each admitted row the pictures and films it is or came with, the newest first, and when
    each was sent; of a stretch of talk, those of its messages."""
    m, p, e = MESSAGES.c, METADATA.tables["media_item"].c, EDGE.c
    media, sent = METADATA.tables["media_item"], m.id == p.message_id
    none = sa.cast(sa.literal([], pg.ARRAY(sa.Text)), pg.ARRAY(sa.Text))
    # Neither a sticker nor the cover of a link takes the place of a picture. Postgres takes "= 0"
    # to keep next to nothing, and would then begin with every picture of the unit.
    sticker = sa.func.strpos(sa.func.coalesce(m.body, ""),
                             sa.literal("[sticker ") + sa.func.left(p.sha256, HANDLE_CHARS))
    asked = sa.union_all(
        sa.select(p.graph_id.label("group"), p.graph_id.label("item"), none.label("link")).where(
            p.unit == unit, p.graph_id.in_(graph_ids)),
        sa.select(m.graph_id, p.graph_id, none).select_from(media.join(MESSAGES, sent)).where(
            p.unit == unit, m.unit == unit, m.graph_id.in_(graph_ids)),
        sa.select(e.src_id, p.graph_id, pg.array([e.id])).select_from(
            EDGE.join(MESSAGES, m.graph_id == e.dst_id).join(media, sent)).where(
            p.unit == unit, m.unit == unit, e.unit == unit, e.type == "cites", e.state == "live",
            e.src_id.in_(graph_ids)),
    ).subquery("asked")
    return sa.select(asked.c.item, asked.c.group, asked.c.link, m.ts, *_CARRIED).select_from(
        asked.join(media, p.graph_id == asked.c.item).join(MESSAGES, sent)).where(
        p.unit == unit, m.unit == unit, p.state == "live", sticker <= 0,
        p.role.is_distinct_from(COVER_ROLE)).order_by(m.ts.desc(), p.graph_id)


async def media_shown(
    conn: AsyncConnection, unit: str, messages: Collection[str], clearance: Clearance,
) -> dict[str, dict[str, str]]:
    """What each picture of `messages`, which the reader may see, shows: by the message's graph
    id and the picture's handle there. One that they may not see, was revoked or is not described
    is missing."""
    if not messages:
        return {}
    m, p = MESSAGES.c, METADATA.tables["media_item"].c
    found = await conn.execute(sa.select(
        m.graph_id, sa.func.left(p.sha256, HANDLE_CHARS),
        media_reading(p.sha256, None)["description"].astext,
        p.graph_id, p.origin_room, p.lineage,
    ).join(MESSAGES, m.id == p.message_id).where(
        m.unit == unit, p.unit == unit, m.graph_id.in_(sorted(messages)), p.state == "live",
        graph_visible(METADATA.tables["media_item"], unit=unit),
        ~sa.func.nora_media_revoked(unit, p.sha256)))
    shown: dict[str, dict[str, str]] = {}
    for message, handle, description, record, origin, lineage in found:
        if description and clearance.permits(
                lineage, origin=origin, source="media_item", record=record):
            shown.setdefault(message, {})[handle] = description
    return shown


def _open_holdings(session: _MemberSession, after: str | None) -> sa.CompoundSelect[Any]:
    """The open intentions and open situations a page shows, by id, however old."""
    i, c = INTENTION.c, CLAIM.c
    unit, clearance = session.unit, session.scope.clearance
    return sa.union_all(
        sa.select(i.id.label("id")).where(
            *readable(INTENTION, unit, clearance), i.state == "open",
            shown_on_a_page(INTENTION), i.id > (after or "")),
        sa.select(c.id).where(
            *readable(CLAIM, unit, clearance), c.part == "situation", c.state == "live",
            shown_on_a_page(CLAIM), c.id > (after or ""),
            c.valid_to.is_(None) | (c.valid_to > session._time.clock)),
    ).order_by("id")


@functools.cache
def _leaving() -> sa.Select[Any]:
    # As two arrays, so that the statement is one and the same however many sources it has.
    ids, after = (sa.bindparam(name, type_=pg.ARRAY(sa.Text)) for name in ("sources", "after"))
    keys = sa.func.unnest(ids, after).table_valued(
        sa.column("src", sa.Text), sa.column("after", sa.Text),
    ).render_derived(name="holding_sources")
    e = EDGE.c
    leaving = sa.select(e.id).where(
        e.unit == _UNIT, e.src_id == keys.c.src, e.type.in_(LINE_TYPES), e.state == "live",
        e.id > keys.c.after,
    ).order_by(e.id).limit(_CAP).correlate(keys).lateral()
    # Ordered here too: the walk goes on after the last id of each source.
    return sa.select(keys.c.src, leaving.c.id).select_from(
        keys.join(leaving, sa.true())).order_by(leaving.c.id)


async def outbound_edge_ids(
    conn: AsyncConnection, unit: str, sources: tuple[tuple[str, str], ...], cap: int,
) -> tuple[tuple[str, str], ...]:
    """Each source's live edges of the line types after its edge id `after` ("" for the first),
    at most `cap` a source, by id."""
    if not sources:
        return ()
    ids, after = zip(*sources, strict=True)
    asked = {_UNIT.key: unit, "sources": list(ids), "after": list(after), "cap": cap}
    return tuple((src, key) for src, key in await conn.execute(_leaving(), asked))


def but_withheld(
    values: tuple[_T, ...], cause: str | None, stop: GraphStop | None = None,
) -> GraphReadResult[_T]:
    """What a read answers beside the rows it left out for `cause`, if any."""
    return GraphReadResult("unavailable" if cause else "ok", values, stop, cause)


def examined(limit: int) -> int:
    """How many candidates a page looks at before it says that it is short."""
    return limit + SPARE + 4 * max(limit + 1, LARGER)


async def window_rows(
    session: _MemberSession, span: Window, after: Key | None, limit: int,
    keep: Callable[[GraphRow], bool],
) -> GraphReadResult[GraphRow]:
    scope, refs = session.scope, session.searched()
    asked: dict[str, Any] = {
        _UNIT.key: scope.unit, _VIEWER_IDS.key: sorted(scope.viewer_ids),
        **{_room_key(index): ref for index, ref in enumerate(refs)},
        "since": span.since, "until": span.until}

    statement = _candidates(len(refs), bool(refs), after is not None)
    if after is not None:
        asked |= {"after_at": after[0], "after_key": after[1]}

    async def newest(skip: int, size: int) -> Sequence[Any]:
        # Its text is written once, so how many it gives is bound like everything else.
        return () if statement is None else (await session._conn.execute(
            statement, asked | {TAKEN.key: skip + size, SIZE.key: size})).all()

    return await find(session, newest, limit, keep=keep, within=examined(limit), projection="shape")


async def open_rows_range(
    session: _MemberSession, after: str | None, limit: int, keep: Callable[[GraphRow], bool],
) -> GraphReadResult[GraphRow]:
    return await find(session, _open_holdings(session, after), limit, keep=keep,
                      within=examined(limit), projection="shape")


async def holding_lines(
    session: _MemberSession, sources: tuple[str, ...],
) -> GraphReadResult[GraphEdge]:
    """The lines leaving `sources` whose both ends the member may see, in source order. A row,
    and then the page, is read until it has one line more than it carries, so a hidden end never
    counts; later rows may then have fewer. Past either, or a row's examined edges, it stops."""
    if session._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed")
    place = {source: index for index, source in enumerate(sources)}
    kept: dict[str, list[GraphEdge]] = {source: [] for source in sources}
    examined, after = dict.fromkeys(sources, 0), dict.fromkeys(sources, "")
    walking, stop, cut, shown = list(sources), None, len(sources), 0
    withheld: str | None = None
    try:
        async with asyncio.timeout_at(session._deadline):
            while walking and shown <= LINES_PER_PAGE:
                found = await outbound_edge_ids(
                    session._conn, session.unit, tuple((key, after[key]) for key in walking),
                    LINES_PER_ROW + 1)
                by_source: dict[str, list[str]] = {}
                for source, key in found:
                    by_source.setdefault(source, []).append(key)
                queue, following = list(walking), []
                while queue and shown <= LINES_PER_PAGE:
                    # At most a page's lines and a row's edges: one statement takes them.
                    piece = _piece(queue, by_source, LINES_PER_PAGE + 1 - shown)
                    ids = tuple(key for source in piece for key in by_source.get(source, ()))
                    admitted, cause = await _admitted_lines(session, ids)
                    withheld = withheld or cause
                    for source in piece:
                        keys = by_source.get(source, [])
                        examined[source] += len(keys)
                        carried = min(len(kept[source]), LINES_PER_ROW)
                        for key in keys:
                            # Two rows a line led to may be told as one: it is one line then.
                            if key in admitted and admitted[key] not in kept[source]:
                                kept[source].append(admitted[key])
                        shown += min(len(kept[source]), LINES_PER_ROW) - carried
                        if shown > LINES_PER_PAGE:
                            cut = min(cut, place[source] + 1)
                            break
                        if len(keys) <= LINES_PER_ROW or len(kept[source]) > LINES_PER_ROW:
                            continue
                        if examined[source] >= LINES_EXAMINED_PER_ROW:
                            stop = GraphStop("edges", "candidates")
                            continue
                        after[source] = keys[-1]
                        following.append(source)
                walking = [source for source in following if place[source] < cut]
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError):
        return GraphReadResult("unavailable", cause="statement_failed")
    if any(len(kept[source]) > LINES_PER_ROW for source in sources[:cut]):
        stop = stop or GraphStop("edges", "rows")
    lines = [edge for source in sources for edge in sorted(
        kept[source][:LINES_PER_ROW], key=lambda edge: (edge.type, edge.target))]
    if len(lines) > LINES_PER_PAGE:
        stop = GraphStop("edges", "edges")
    return but_withheld(tuple(lines[:LINES_PER_PAGE]), withheld, stop)


def _piece(queue: list[str], by_source: dict[str, list[str]], need: int) -> list[str]:
    """Whole sources off the front of `queue` until their edges reach `need`."""
    piece = [queue.pop(0)]
    count = len(by_source.get(piece[0], ()))
    while queue and count < need:
        count += len(by_source.get(queue[0], ()))
        piece.append(queue.pop(0))
    return piece


async def note_ids(
    session: _MemberSession, targets: tuple[str, ...],
) -> GraphReadResult[tuple[str, str]]:
    """The live claims that rest on or cite each of `targets`, newest first: (target, claim),
    where the member may see the line and both its ends."""
    found = await find(session, note_edges(session.unit, targets), NOTES)
    return found.carrying(tuple((row.edge.target, row.edge.source) for target in targets
                                for row in found.of(target, NOTES) if row.edge is not None))


async def _admitted_lines(
    session: _MemberSession, ids: tuple[str, ...],
) -> tuple[dict[str, GraphEdge], str | None]:
    """Each edge of `ids` with both ends seen, to the row its end is told as, and why one is not."""
    if not ids:
        return {}, None
    session.know_tables(dict.fromkeys(ids, "edge"))
    admitted, ends = await session._admit_with_endpoints(ids)
    # A deleted source's tombstone says no more where it was said, and an end the read could
    # never send would say it exists: no line is drawn to either.
    edges = {key: row.edge for key, row in session._structural_rows(admitted).items()
             if row.edge is not None and row.state == "live"}
    targets = {edge.target for edge in edges.values()}
    shown = await told_rows(session, {
        key: row for key, row in session._structural_rows(ends).items()
        if key in targets and not row.deleted_source and sent_as(row) is not None})
    lines = {key: replace(edge, target=shown[edge.target].graph_id)
             for key, edge in edges.items() if edge.target in shown}
    causes = {row.graph_id: row.unavailable for row in shown.values()}
    kept = {key: edge for key, edge in lines.items() if causes[edge.target] is None}
    return kept, next((cause for edge in lines.values() if (cause := causes[edge.target])), None)
