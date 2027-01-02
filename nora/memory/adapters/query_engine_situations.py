"""The unit's open situations a member may see, the one last told of first, in steps: a step finds
candidates by time in the rooms of the member's clearance and admits each, so a row that is kept
back takes nobody's place (docs/design/cognition/query-engine.md «Cost»)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Any, TypeVar

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.graph_time_schema import row_time
from nora.infra.sql.graph_words import words_of
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_entities import versions_of
from nora.memory.adapters.query_engine_ranges import listed, ties
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import REVISIONS_UNREAD, GraphReadResult, GraphRow

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

T = TypeVar("T")
Place = tuple[datetime, str]


async def open_situations(
    session: _MemberSession, *, room: str | None, people: tuple[str, ...], thing: str | None,
    quiet: bool, after: Place | None, step: int,
) -> AsyncGenerator[GraphReadResult[GraphRow], None]:
    """Those that have not ended, `step` candidates at a time: of the shared room with the key
    `room`, about any id in `people`, or about `thing`. Without `quiet`, those that are quiet
    whoever reads them are left out; whoever reads asks again of the rest."""
    versions: tuple[str, ...] | None = None
    if thing is not None:
        found = await _asked(session, _versions(session, thing))
        if found.cause is not None:
            yield GraphReadResult(found.status, cause=found.cause)
        versions = found.values
        if not versions:
            return
    while True:
        batch = await _asked(session, _batch(
            session, room, people, versions, quiet=quiet, after=after, step=step))
        if batch.status == "unavailable":
            yield GraphReadResult("unavailable", cause=batch.cause)
            return
        places = batch.values
        if places and versions is not None:
            linked = await _asked(session, _linked(
                session, tuple(key for _, key in places), versions))
            if linked.status == "unavailable":
                yield linked.carrying(())
                return
            places = tuple(place for place in places if place[1] in linked.values)
        if places:
            session.know_tables({key: "claim" for _, key in places})
            yield await session.open_rows(tuple(key for _, key in places))
        if len(batch.values) < step:
            return
        after = batch.values[-1]


async def cut_words(
    session: _MemberSession, texts: tuple[str, ...], *, singles: bool,
) -> GraphReadResult[frozenset[str]]:
    """The words of each of `texts`, as every search of the graph cuts them, in their order."""
    async def cut() -> GraphReadResult[frozenset[str]]:
        given = sa.func.unnest(sa.cast(list(texts), sa.ARRAY(sa.Text))).table_valued(
            "text", with_ordinality="place").render_derived(name="given")
        rows = await session._conn.scalars(sa.select(
            words_of(given.c.text, singles=singles)).order_by(given.c.place))
        return GraphReadResult("ok", tuple(frozenset(row or ()) for row in rows))
    return await _asked(session, cut()) if texts else GraphReadResult("ok")


async def _asked(
    session: _MemberSession, work: Coroutine[Any, Any, GraphReadResult[T]],
) -> GraphReadResult[T]:
    if session._closed:
        work.close()
        return GraphReadResult("unavailable", cause="snapshot_closed")
    try:
        async with asyncio.timeout_at(session._deadline):
            return await work
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError):
        return GraphReadResult("unavailable", cause="statement_failed")


async def _batch(
    session: _MemberSession, room: str | None, people: tuple[str, ...],
    versions: tuple[str, ...] | None, *, quiet: bool, after: Place | None, step: int,
) -> GraphReadResult[Place]:
    unit, now = session.unit, session._time.clock
    c, e, at = CLAIM.c, EDGE.c, row_time(CLAIM)
    found = sa.select(at.label("at"), c.id).where(
        c.unit == unit, c.part == "situation", c.state == "live",
        c.exposure.in_(("external", "location")), c.valid_to.is_(None) | (c.valid_to > now),
        c.origin_room.in_(session.searched(room)) | (
            c.origin_room.is_(None) if room is None else sa.false()))
    if not quiet:
        found = found.where(listed(c, now, ties(unit, now), session.zone))
    if people:
        found = found.where(c.identities.overlap(list(people)))
    if versions is not None:
        found = found.where(sa.exists().where(
            e.unit == unit, e.src_id == c.id, e.dst_id.in_(versions), e.type == "about",
            e.state == "live"))
    if after is not None:
        found = found.where(at <= after[0], sa.or_(at < after[0], c.id > after[1]))
    rows = await session._conn.execute(found.order_by(at.desc(), c.id).limit(step))
    return GraphReadResult("ok", tuple(rows.tuples()))


async def _versions(session: _MemberSession, thing: str) -> GraphReadResult[str]:
    """Each version of `thing` the member may see."""
    # A person, a room and Nora have graph ids no page gives: one of those finds nothing.
    roots = {row.graph_id: row for row, _ in await session._open((thing,), "structure")
             if row.kind == "entity" and row.pointer is None and not row.deleted_source}
    current, cut = await advance_revisions(session, roots)
    versions, whole = await versions_of(session, tuple({r.graph_id for r in current.values()}))
    unread = cut or not whole
    return GraphReadResult(
        "partial" if unread else "ok", tuple(key for keys in versions.values() for key in keys),
        cause=REVISIONS_UNREAD if unread else None)


async def _linked(
    session: _MemberSession, ids: tuple[str, ...], versions: tuple[str, ...],
) -> GraphReadResult[str]:
    """Those of `ids` with a link to one of `versions` the member may see with both its ends."""
    e = EDGE.c
    links = tuple(await session._conn.scalars(sa.select(e.id).where(
        e.unit == session.unit, e.src_id.in_(ids), e.dst_id.in_(versions), e.type == "about",
        e.state == "live", not_about_sighting(e)).order_by(e.id)))
    admitted, _ = await session._admit_with_endpoints(links)
    return GraphReadResult("ok", tuple({
        row.edge.source for row in session._structural_rows(admitted).values()
        if row.edge is not None and row.state == "live"}))
