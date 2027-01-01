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
)
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.adapters.query_engine_ranges import never_sent
from nora.memory.adapters.query_engine_rows import GraphReadError, media_reading
from nora.memory.adapters.query_engine_told import (
    _stands,
    note_edge_ids,
    says_something,
    told_rows,
)
from nora.memory.adapters.query_engine_walk import FAULTS
from nora.memory.domain.holdings import (
    LINE_TYPES,
    LINES_EXAMINED_PER_ROW,
    LINES_PER_PAGE,
    LINES_PER_ROW,
    Window,
    sent_as,
)
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    GraphEdge,
    GraphReadResult,
    GraphRow,
    GraphStop,
    MessageMedia,
)

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

#: The first candidates examined are the page and a few to spare, since each one opened costs
#: pages of the disk. Where too many of them are hidden, `ROUNDS` larger batches follow: a page
#: short of its limit is partial only past this many hidden candidates.
SPARE = 25
MIN_BATCH = 251
ROUNDS = 4
#: One part in this many of a read's time is for what follows the lines of its rows: less than is
#: left by what looks for them, so that it never takes all the time of their lines.
_LINES_LEAVE = 8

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


def _rooms(table: sa.Table, refs: Sequence[Any], roomless: bool) -> list[Any]:
    rooms: list[Any] = [table.c.origin_room == ref for ref in refs]
    return [*rooms, table.c.origin_room.is_(None)] if roomless else rooms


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
    if "build_id" in table.c:
        # A count of a build that is no longer current is never opened.
        extra.append(table.c.build_id == current_build_id())
    if follows:
        extra += [at <= _AFTER_AT, sa.or_(at < _AFTER_AT, key > _AFTER_KEY)]
    return [
        sa.select(key.label("id"), at.label("at"),
                  sa.literal_column(f"'{table.name}'", sa.Text).label("source"))
        .where(table.c.unit == _UNIT, room, shown, at > _SINCE, at <= _UNTIL, *extra)
        # The room is one value here; naming it keeps a roomless read in key order too.
        .order_by(table.c.origin_room, at.desc(), key).limit(_CAP)
        for room in _rooms(table, refs, roomless)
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
        union.c.at.desc(), union.c.id).limit(_CAP)


async def holding_candidates(
    conn: AsyncConnection, unit: str, refs: tuple[str, ...], roomless: bool,
    viewer_ids: Collection[str], span: Window, after: Key | None, cap: int,
) -> tuple[tuple[Key, str], ...]:
    """Up to `cap` rows a member could be sent, of every kind that says something, by (time
    desc, id), after `after`, each with its table: one ordered read per room and table, and one
    for roomless rows, merged."""
    statement = _candidates(len(refs), roomless, after is not None)
    if statement is None:
        return ()
    asked: dict[str, Any] = {
        _UNIT.key: unit, _VIEWER_IDS.key: sorted(viewer_ids),
        **{_room_key(index): ref for index, ref in enumerate(refs)},
        "since": span.since, "until": span.until, "cap": cap,
    }
    if after is not None:
        asked |= {"after_at": after[0], "after_key": after[1]}
    return tuple(((at, key), table) for key, at, table in await conn.execute(statement, asked))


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


def _carried(row: Any) -> MessageMedia:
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
    return tuple(_carried(row) for row in found)


async def newest_media(
    conn: AsyncConnection, unit: str, graph_ids: tuple[str, ...], each: int,
    rooms: tuple[str, ...], carries: Callable[[str, str | None, Any], bool],
) -> tuple[tuple[str, int, MessageMedia], ...]:
    """By each admitted row the newest pictures and films it is or came with, `each` at most, and
    when each was sent; of a stretch of talk, those that a link from `rooms` `carries` to it.
    None is admitted yet, and who may see one is not asked here."""
    m, p, e = MESSAGES.c, METADATA.tables["media_item"].c, EDGE.c
    media, sent = METADATA.tables["media_item"], m.id == p.message_id
    # Neither a sticker nor the cover of a link takes the place of a picture. Postgres takes "= 0"
    # to keep next to nothing, and would then begin with every picture of the unit.
    sticker = sa.func.strpos(sa.func.coalesce(m.body, ""),
                             sa.literal("[sticker ") + sa.func.left(p.sha256, HANDLE_CHARS))
    here = (p.unit == unit, m.unit == unit, p.state == "live", sticker <= 0,
            p.role.is_distinct_from(COVER_ROLE))
    asked = sa.union_all(
        sa.select(p.graph_id.label("asked"), p.graph_id.label("item"),
                  sa.null().cast(sa.Text).label("line")).where(
            p.unit == unit, p.graph_id.in_(graph_ids)),
        sa.select(m.graph_id, p.graph_id, sa.null()).select_from(
            media.join(MESSAGES, sent)).where(
            *here, m.graph_id.in_(graph_ids)),
        sa.select(e.src_id, p.graph_id, e.id).select_from(
            EDGE.join(MESSAGES, m.graph_id == e.dst_id).join(media, sent)).where(
            *here, e.unit == unit, e.type == "cites", e.state == "live",
            e.src_id.in_(graph_ids), sa.or_(e.origin_room.is_(None), e.origin_room.in_(rooms))),
    ).subquery("asked")
    place = sa.func.row_number().over(
        partition_by=asked.c.asked, order_by=(m.ts.desc(), p.graph_id)).label("place")
    ranked = sa.select(asked.c.asked, asked.c.line, m.ts, place, *_CARRIED).select_from(
        asked.join(media, p.graph_id == asked.c.item).join(MESSAGES, sent)).where(
        *here).subquery("ranked")
    found = await conn.execute(sa.select(ranked, e.origin_room, e.lineage).outerjoin(
        EDGE, sa.and_(e.unit == unit, e.id == ranked.c.line)).where(
        # Asked of the few that are left, for it is asked of each line by itself.
        ranked.c.place <= each, sa.or_(ranked.c.line.is_(None), ~sa.func.nora_graph_revoked(
            unit, ranked.c.line, "edge", ranked.c.line))).order_by(
        ranked.c.asked, ranked.c.place))
    return tuple((row.asked, row.ts, _carried(row)) for row in found
                 if row.line is None or carries(row.line, row.origin_room, row.lineage))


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


async def open_holding_ids(
    conn: AsyncConnection, unit: str, refs: tuple[str, ...], roomless: bool, clock: datetime,
    after: str | None, cap: int,
) -> tuple[str, ...]:
    """Up to `cap` open intentions and open situations a member could be sent, by id, however
    old: what is still open is few, and each kind is read from its own index of open rows."""
    if not refs and not roomless:
        return ()
    i, c = INTENTION.c, CLAIM.c
    shown = ("external", "location")
    later = (lambda column: column > after) if after is not None else (lambda column: sa.true())
    intentions = sa.select(i.id).where(
        i.unit == unit, i.state == "open", i.exposure.in_(shown), sa.or_(*_rooms(
            INTENTION, refs, roomless)), later(i.id),
    ).order_by(i.id).limit(cap)
    situations = sa.select(c.id).where(
        c.unit == unit, c.part == "situation", c.state == "live", c.exposure.in_(shown),
        c.valid_to.is_(None) | (c.valid_to > clock), sa.or_(*_rooms(CLAIM, refs, roomless)),
        later(c.id),
    ).order_by(c.id).limit(cap)
    union = sa.union_all(intentions, situations).subquery()
    return tuple(await conn.scalars(sa.select(union.c.id).order_by(union.c.id).limit(cap)))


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


async def range_rows(
    session: _MemberSession, limit: int, keep: Callable[[GraphRow], bool],
    next_batch: Callable[[Any, int], Any], last: Callable[[Any], Any],
) -> GraphReadResult[GraphRow]:
    """Admit batches of candidates in their order until `limit + 1` rows are kept, the
    candidates run out, or the page's rounds are spent (its stop). A row it would keep but for its
    withheld content is left out, and the answer names that cause (`rows_withheld`)."""
    larger, after = max(limit + 1, MIN_BATCH), None
    kept: list[GraphRow] = []
    withheld: str | None = None
    on_page: str | None = None
    for batch in (min(limit + 1 + SPARE, larger), *(larger,) * ROUNDS):
        try:
            async with asyncio.timeout_at(session._deadline):
                found = await next_batch(after, batch)
        except (sa.exc.SQLAlchemyError, TimeoutError):
            return GraphReadResult("unavailable", cause="statement_failed")
        if not found:
            return but_withheld(tuple(kept), withheld)
        opened = await session.open_rows(
            tuple(last(key) for key in found), projection="shape")
        if opened.stop or (opened.cause and not opened.rows_withheld):
            return GraphReadResult("unavailable", cause=opened.cause or "range_admission")
        if opened.cause == LINKS_UNREAD:
            withheld = withheld or opened.cause  # Which rows is not told: each reads as absent.
        rows = {row.graph_id: row for row in opened.values}
        for key in found:
            row = rows.get(last(key))
            if row is None or not keep(row):
                continue
            if row.unavailable is not None:
                withheld = withheld or row.unavailable
                continue
            kept.append(row)
            if len(kept) == limit:
                on_page = withheld
            if len(kept) > limit:
                # One left out past the page's last row is the next page's to name.
                return but_withheld(tuple(kept), on_page)
        if len(found) < batch:
            return but_withheld(tuple(kept), withheld)
        after = found[-1]
    return but_withheld(tuple(kept), withheld, GraphStop("range", "candidates"))


def but_withheld(
    values: tuple[_T, ...], cause: str | None, stop: GraphStop | None = None,
) -> GraphReadResult[_T]:
    """What a read answers beside the rows it left out for `cause`, if any."""
    return GraphReadResult("unavailable" if cause else "ok", values, stop, cause)


async def window_rows(
    session: _MemberSession, span: Window, after: Key | None, limit: int,
    keep: Callable[[GraphRow], bool],
) -> GraphReadResult[GraphRow]:
    scope = session.scope
    refs = session.searched()

    async def batch(examined: Key | None, cap: int) -> tuple[Key, ...]:
        found = await holding_candidates(
            session._conn, scope.unit, refs, bool(refs), scope.viewer_ids, span,
            examined or after, cap)
        session.know_tables({key[1]: table for key, table in found})
        return tuple(key for key, _ in found)

    return await range_rows(session, limit, keep, batch, lambda key: key[1])


async def open_rows_range(
    session: _MemberSession, after: str | None, limit: int, keep: Callable[[GraphRow], bool],
) -> GraphReadResult[GraphRow]:
    scope = session.scope
    refs = session.searched()

    async def batch(examined: str | None, cap: int) -> tuple[str, ...]:
        return await open_holding_ids(
            session._conn, scope.unit, refs, bool(refs), session._time.clock,
            examined or after, cap)

    return await range_rows(session, limit, keep, batch, lambda key: key)


async def holding_lines(
    session: _MemberSession, sources: tuple[str, ...],
) -> GraphReadResult[GraphEdge]:
    """The lines leaving `sources` whose both ends the member may see, in source order. A row,
    and then the page, is read until it has one line more than it carries, so a hidden end never
    counts; later rows may then have fewer. Lines that time ends are said to be unread."""
    if session._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed")
    place = {source: index for index, source in enumerate(sources)}
    kept: dict[str, list[GraphEdge]] = {source: [] for source in sources}
    after = dict.fromkeys(sources, "")
    walking, stop, cut, shown = list(sources), None, len(sources), 0
    size, withheld, unread = LINES_PER_ROW + 1, None, False
    try:
        async with session.apart():
            while walking and shown <= LINES_PER_PAGE:
                await session.begin_scan(_LINES_LEAVE)
                found = await outbound_edge_ids(
                    session._conn, session.unit, tuple((key, after[key]) for key in walking),
                    size)
                by_source: dict[str, list[str]] = {}
                for source, key in found:
                    by_source.setdefault(source, []).append(key)
                queue, following = list(walking), []
                while queue and shown <= LINES_PER_PAGE:
                    # At most a page's lines and a row's edges: one statement takes them.
                    piece = _piece(queue, by_source, LINES_PER_PAGE + 1 - shown)
                    ids = tuple(key for source in piece for key in by_source.get(source, ()))
                    admitted: dict[str, GraphEdge] = {}
                    # An edge has two ends, and no more of them are admitted together than that.
                    most = max(1, session._budget.edges // 2)
                    for at in range(0, len(ids), most):
                        await session.begin_scan(_LINES_LEAVE)
                        lines, cause = await _admitted_lines(session, ids[at:at + most])
                        admitted |= lines
                        withheld = withheld or cause
                    for source in piece:
                        keys = by_source.get(source, [])
                        carried = min(len(kept[source]), LINES_PER_ROW)
                        for key in keys:
                            # Two rows a line led to may be told as one: it is one line then.
                            if key in admitted and admitted[key] not in kept[source]:
                                kept[source].append(admitted[key])
                        shown += min(len(kept[source]), LINES_PER_ROW) - carried
                        if shown > LINES_PER_PAGE:
                            cut = min(cut, place[source] + 1)
                            break
                        if len(keys) < size or len(kept[source]) > LINES_PER_ROW:
                            continue
                        after[source] = keys[-1]
                        following.append(source)
                walking = [source for source in following if place[source] < cut]
                # What is hidden may be very much, and is then passed in longer steps.
                size = max(size, min(2 * size, LINES_EXAMINED_PER_ROW))
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except FAULTS:
        unread = True
    if any(len(kept[source]) > LINES_PER_ROW for source in sources[:cut]):
        stop = GraphStop("edges", "rows")
    given = tuple(edge for source in sources for edge in sorted(
        kept[source][:LINES_PER_ROW], key=lambda edge: (edge.type, edge.target)))
    if len(given) > LINES_PER_PAGE:
        stop = GraphStop("edges", "edges")
    given = given[:LINES_PER_PAGE]
    return (GraphReadResult("partial", given, stop, "statement_failed") if unread else
            but_withheld(given, withheld, stop))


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
    if session._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed")
    if not targets:
        return GraphReadResult("ok")
    try:
        async with asyncio.timeout_at(session._deadline):
            ids = await note_edge_ids(session._conn, session.unit, targets)
            admitted, _ = await session._admit_with_endpoints(ids)
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError):
        return GraphReadResult("unavailable", cause="statement_failed")
    rows = session._structural_rows(admitted)
    return GraphReadResult("ok", tuple(
        (edge.target, edge.source) for key in ids
        if key in rows and (edge := rows[key].edge) is not None))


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
