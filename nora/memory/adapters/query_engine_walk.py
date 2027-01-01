"""The member's query over holdings: what words, a meaning or an id lead to, and where the links of
what was found go on.

What may not be told is left out in each statement as far as a statement can tell, and every row,
link and end is then admitted like any other. All of it before a place is given or anything is
counted, so a page tells nothing of what it withholds (cognition/retrieval.md «The walk»).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH

from nora.domain.lineage import PLAY, PRESENCE
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_SEARCH
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_matches import exchange_rows, ranked_matches
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_told import told_rows
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.holdings import FORMS, SENT_PARTS, WALKED, is_found
from nora.memory.domain.query_engine import (
    REVISIONS_UNREAD,
    GraphEdge,
    GraphReadResult,
    GraphRow,
    GraphStep,
    GraphStop,
)
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalUnavailableError

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

#: How many links of one row are examined: first as many as a row mostly has, then, where those
#: led to too little, up to as many as the lines of a list are looked for among.
LINKS_EXAMINED = (64, 960)
_SEARCHED = frozenset({"claim", "intention", "entity", *FORMS})
#: A source that is from no room of `$rooms`, or of a kind in `$kinds`, wherever a lineage holds it.
_CLOSED_SOURCE = (
    'strict $.** ? (@.type() == "array" && @[0].type() == "string" && ('
    '@[0] == $kinds[*] || (@[2].type() == "string" && !(@[2] == $rooms[*]))))')
_FAULTS = (sa.exc.SQLAlchemyError, TimeoutError, RetrievalUnavailableError)


def _exposures(session: _MemberSession) -> tuple[str, ...]:
    return ("external",) if session.scope.outside else ("external", "location")


def _may_be_read(session: _MemberSession) -> sa.ColumnElement[bool]:
    """Whether a claim is of a part a page holds, and no belief about somebody else."""
    c = CLAIM.c
    return sa.and_(c.part.in_(sorted(SENT_PARTS)), sa.or_(
        c.part == "situation", c.identities.contained_by(sorted(session.scope.viewer_ids))))


def _rooms(session: _MemberSession) -> list[str]:
    return sorted(session.scope.clearance.rooms | session.scope.clearance.told)


def _closed_source(session: _MemberSession, lineage: Any) -> sa.ColumnElement[bool]:
    """Whether a row was drawn from a room that is closed, or from what never leaves Nora."""
    asked = {"rooms": _rooms(session), "kinds": [PLAY, PRESENCE] if session.scope.outside else []}
    return sa.func.jsonb_path_exists(
        lineage, sa.cast(sa.literal(_CLOSED_SOURCE), JSONPATH), sa.cast(asked, JSONB))


def _searchable(session: _MemberSession) -> tuple[sa.ColumnElement[bool], ...]:
    """What the index itself can tell of the limits of a page, and of what may leave Nora."""
    s, c = GRAPH_SEARCH.c, CLAIM.c
    claim = sa.exists(sa.select(c.id).where(
        c.unit == s.unit, c.id == s.graph_id, _may_be_read(session)))
    ended = (sa.or_(s.table_name != "intention", s.state == "open"),)
    return (s.exposure.in_(_exposures(session)), s.table_name.in_(sorted(_SEARCHED)),
            ~_closed_source(session, s.lineage),
            sa.or_(s.table_name != "claim", claim), *(ended if session.scope.outside else ()))


async def _as_found(
    session: _MemberSession, rows: Mapping[str, GraphRow],
) -> dict[str, GraphRow]:
    """Each of the admitted `rows` as this read gives it; one that it never gives is missing."""
    told = await told_rows(session, {key: row for key, row in rows.items() if is_found(row)})
    return {key: row for key, row in told.items() if is_found(row)}


async def current_found(
    session: _MemberSession, ids: tuple[str, ...],
) -> GraphReadResult[GraphRow]:
    """What each of `ids` is now, once each and in their order, where the member may see it."""
    try:
        async with session.apart():
            return await _heads(session, ids)
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except _FAULTS:
        return GraphReadResult("partial", cause="statement_failed")


async def _heads(session: _MemberSession, ids: tuple[str, ...]) -> GraphReadResult[GraphRow]:
    opened = await session._open(ids, "structure")
    current, cut = await advance_revisions(session, {row.graph_id: row for row, _ in opened})
    found = await _as_found(session, current)
    rows = {found[key].graph_id: found[key] for key in ids if key in found}
    return GraphReadResult("partial" if cut else "ok", tuple(rows.values()),
                           cause=REVISIONS_UNREAD if cut else None)


async def matching(
    session: _MemberSession, words: str, places: int, *, titles: bool = False,
    model: str | None = None, embedding: list[float] | None = None,
) -> GraphReadResult[GraphRow]:
    """The `places` rows nearest to `words`, or to the meaning `embedding` of them, best first."""
    try:
        async with session.apart():
            rows, whole = await ranked_matches(
                session, RetrievalAnchors(query=words), places, titles=titles, model=model,
                embedding=embedding, where=_searchable(session))
            found = await _heads(session, tuple(row.graph_id for row in rows))
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except _FAULTS:
        return GraphReadResult("partial", cause="statement_failed")
    return found if whole else replace(found, stop=GraphStop("lexical", "breadth"))


def _links(
    session: _MemberSession, keys: Collection[str], skip: int, size: int,
) -> sa.Select[Any]:
    """Of each of `keys` its links after the first `skip`, the newest first."""
    # The evidence a row cites comes after all else it is joined to.
    # ponytail: all links of a row are sorted, which is well for the hundreds one has; a person, who
    # has very many, is an internal row and no start.
    c, end = EDGE.c, CLAIM.c
    start = sa.func.unnest(sa.bindparam(None, [*keys], ARRAY(sa.Text))).table_valued(
        sa.column("key", sa.Text)).render_derived(name="walked_keys")
    closed = sa.exists(sa.select(end.id).where(
        end.unit == c.unit, end.id.in_((c.src_id, c.dst_id)), sa.not_(_may_be_read(session))
    ).correlate(EDGE))
    links = sa.select(c.id).where(
        c.unit == session.unit, sa.or_(c.src_id == start.c.key, c.dst_id == start.c.key),
        c.type.in_(WALKED), c.state == "live", c.exposure.in_(_exposures(session)),
        sa.or_(c.origin_room.is_(None), c.origin_room.in_(_rooms(session))),
        not_about_sighting(c), ~closed, ~_closed_source(session, c.lineage),
    ).order_by(
        sa.and_(c.type == "cites", c.src_id == start.c.key),
        sa.func.coalesce(c.occurred_at, c.asserted_at).desc(), c.id.desc(),
    ).offset(skip).limit(size).correlate(start).lateral()
    return sa.select(start.c.key, links.c.id).select_from(sa.join(start, links, sa.true()))


async def _told_as(session: _MemberSession, rows: tuple[str, ...]) -> dict[str, str]:
    """Each row that is told as one of `rows`, with that one, whose own its links then are."""
    # A conversation of one message, and a message that is only a picture.
    m, p = MESSAGES.c, METADATA.tables["media_item"].c
    carriers = tuple(await session._conn.scalars(sa.select(m.graph_id).where(
        m.unit == session.unit, p.unit == session.unit, p.message_id == m.id,
        p.graph_id.in_(rows), m.graph_id.is_not(None))))
    held = session._structural_rows(await session._read_structure(carriers))
    talks = await exchange_rows(session, (*rows, *held))
    held |= {talk.graph_id: talk for talk in talks.values()}
    return {key: row.graph_id for key, row in (await told_rows(session, held)).items()
            if row.graph_id in rows and key != row.graph_id}


class _Around:
    """What the links of some rows lead to, as far as they were read."""

    def __init__(
        self, session: _MemberSession, rows: tuple[str, ...], starts: Mapping[str, str],
        seen: Collection[str],
    ) -> None:
        self._session, self._starts, self._seen = session, starts, seen
        self._steps: dict[str, dict[str, GraphStep]] = {row: {} for row in rows}
        self.new: set[str] = set()

    async def read(self, keys: Collection[str], skip: int, size: int) -> list[str]:
        """Take the next links of `keys`, and say which of these may have more."""
        session = self._session
        found = (await session._conn.execute(_links(session, keys, skip, size))).all()
        ids = tuple(dict.fromkeys(key for _, key in found))
        session.know_tables(dict.fromkeys(ids, "edge"))
        admitted, ends = await session._admit_with_endpoints(ids)
        links = session._structural_rows(admitted)
        rows = await _as_found(session, {
            key: row for key, row in session._structural_rows(ends).items()
            if key not in self._starts})
        for key, link in found:
            if link in links and (edge := links[link].edge) is not None:
                self._take(key, edge, rows)
        taken = Counter(key for key, _ in found)
        return [key for key in keys if taken[key] == size]

    def _take(self, key: str, edge: GraphEdge, rows: Mapping[str, GraphRow]) -> None:
        start = self._starts[key]
        row = rows.get(edge.target if edge.source == key else edge.source)
        if row is None or row.graph_id in self._seen:
            return
        ends = (start, row.graph_id) if edge.source == key else (row.graph_id, start)
        self._steps[start].setdefault(row.graph_id, GraphStep(
            start, GraphEdge(*ends, edge.type), row))
        self.new.add(row.graph_id)

    def by_turns(self) -> tuple[GraphStep, ...]:
        """The first new row of each start before the second of any."""
        turns = [(turn, step) for steps in self._steps.values()
                 for turn, step in enumerate(steps.values())]
        return tuple(step for _, step in sorted(turns, key=lambda one: one[0]))


async def around(
    session: _MemberSession, rows: tuple[str, ...], seen: Collection[str], places: int,
) -> GraphReadResult[GraphStep]:
    """The rows one link away from `rows` that are not `seen`: all of them, or more than fit in
    `places`. Each start gives its first before any gives its second."""
    try:
        async with session.apart():
            starts = {**dict.fromkeys(rows), **await _told_as(session, rows)}
            walk = _Around(session, rows, {
                key: told or key for key, told in starts.items()}, seen)
            (first, rest), stop = LINKS_EXAMINED, None
            for key in await walk.read(tuple(starts), 0, first):
                if len(walk.new) > places:
                    break
                if await walk.read((key,), first, rest):
                    stop = GraphStop("edges", "candidates")
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except _FAULTS:
        return GraphReadResult("partial", cause="statement_failed")
    return GraphReadResult("ok", walk.by_turns(), stop)
