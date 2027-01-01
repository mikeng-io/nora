"""The unit's open situations a member may look among: ids in the order they are asked for, found
only in the rooms of the member's clearance. Each is admitted like any other row by whoever opens
it, so nothing here decides who sees one (docs/design/cognition/query-engine.md «Cost»)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_SEARCH
from nora.infra.sql.graph_time_schema import row_time
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_entities import versions_of
from nora.memory.adapters.query_engine_ranges import listed, ties
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_search import _search_scope, lexical_ranks, newest_scope
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import REVISIONS_UNREAD, GraphReadResult, GraphStop
from nora.memory.domain.retrieval import RetrievalScope
from nora.memory.domain.situations import SituationPlace

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession


async def situation_places(
    session: _MemberSession, *, room: str | None, words: str | None, people: tuple[str, ...],
    thing: str | None, quiet: bool,
) -> GraphReadResult[SituationPlace]:
    """Each situation that has not ended, in the order of the answer: of the shared room with the
    key `room`, by `words`, about any id in `people`, or about `thing`. Without `quiet`, those that
    are quiet whoever reads them are left out; whoever reads asks again of the rest."""
    if session._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed")
    try:
        async with asyncio.timeout_at(session._deadline):
            about, unread = (None, False) if thing is None else await _about(session, thing)
            found = _open(session, room, people, about, quiet=quiet)
            places, whole = await (
                _newest(session, found) if words is None else _ranked(session, found, words))
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError):
        return GraphReadResult("unavailable", cause="statement_failed")
    session.know_tables({place.graph_id: "claim" for place in places})
    return GraphReadResult(
        "partial" if unread else "ok", tuple(sorted(places, key=SituationPlace.sort)),
        None if whole else GraphStop("lexical", "breadth"), REVISIONS_UNREAD if unread else None)


def _open(
    session: _MemberSession, room: str | None, people: tuple[str, ...],
    about: tuple[str, ...] | None, *, quiet: bool,
) -> sa.Select[Any]:
    c, at, unit = CLAIM.c, session._time.clock, session.unit
    found = sa.select(c.id, row_time(CLAIM).label("at")).where(
        c.unit == unit, c.part == "situation", c.state == "live",
        c.exposure.in_(("external", "location")), c.valid_to.is_(None) | (c.valid_to > at),
        c.origin_room.in_(session.searched(room)) | (
            c.origin_room.is_(None) if room is None else sa.false()))
    if not quiet:
        found = found.where(listed(c, at, ties(unit, at)))
    if people:
        found = found.where(c.identities.overlap(list(people)))
    return found if about is None else found.where(c.id.in_(about))


async def _newest(
    session: _MemberSession, found: sa.Select[Any],
) -> tuple[list[SituationPlace], bool]:
    rows = await session._conn.execute(found)
    return [SituationPlace(key, at) for key, at in rows.tuples()], True


async def _ranked(
    session: _MemberSession, found: sa.Select[Any], words: str,
) -> tuple[list[SituationPlace], bool]:
    """Those that hold enough of the words, weighed in talks this member is surely told."""
    s, open_ = GRAPH_SEARCH.c, found.subquery("open_situations")
    scope = RetrievalScope(session.unit, "", False, frozenset(), frozenset(), None, {},
                           clearance=session.scope.clearance)
    keys, whole = await newest_scope(session._conn, sa.select(s.graph_id).where(
        *_search_scope(session.unit, session._time, scope),
        s.graph_id.in_(sa.select(open_.c.id))), scope)
    ranks = lexical_ranks(
        session.unit, session._time, scope, words, scope=keys, titles=True).rows
    rows = await session._conn.execute(sa.select(
        open_.c.id, open_.c.at, ranks.c.named, ranks.c.score).join(
        ranks, ranks.c.graph_id == open_.c.id))
    return [SituationPlace(key, at, named, float(score))
            for key, at, named, score in rows.tuples()], whole


async def _about(session: _MemberSession, thing: str) -> tuple[tuple[str, ...], bool]:
    """The situations linked to a version of `thing` by a link the member may see with both ends."""
    # A person, a room and Nora have graph ids no page gives: one of those finds nothing.
    roots = {row.graph_id: row for row, _ in await session._open((thing,), "structure")
             if row.kind == "entity" and row.pointer is None and not row.deleted_source}
    current, cut = await advance_revisions(session, roots)
    versions, whole = await versions_of(session, tuple({r.graph_id for r in current.values()}))
    e, c = EDGE.c, CLAIM.c
    links = tuple(await session._conn.scalars(sa.select(e.id).join(
        CLAIM, sa.and_(c.unit == e.unit, c.id == e.src_id)).where(
        e.unit == session.unit, e.type == "about", e.state == "live", not_about_sighting(e),
        e.dst_id.in_([key for keys in versions.values() for key in keys]),
        c.part == "situation", c.state == "live").order_by(e.id)))
    told: set[str] = set()
    step = max(1, session._budget.edges // 2)
    for start in range(0, len(links), step):
        admitted, _ = await session._admit_with_endpoints(links[start:start + step])
        told |= {row.edge.source for row in session._structural_rows(admitted).values()
                 if row.edge is not None and row.state == "live"}
    return tuple(sorted(told)), cut or not whole
