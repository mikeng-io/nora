"""The member's query over holdings: what an id leads to now, and where the links of a row go on.

Every row, link and end is admitted before it is given a place or counted, so a page tells nothing
of what it withholds (cognition/retrieval.md «The walk»). What a statement can tell of that it
leaves out as well, only so that less is read.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH

from nora.domain.lineage import PLAY, PRESENCE
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.engine import DRIVER_FAULTS
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_matches import exchange_rows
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
from nora.memory.domain.retrieval import RetrievalUnavailableError

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

#: How many links of one row are followed, of those that are given.
LINKS_FOLLOWED = 1024
#: How many links of each row are read together, as many as one mostly has; and how many at a time
#: of one that has more.
_AT_ONCE, _STEP = 64, 500
#: The tables of every row a query may give.
GIVEN = frozenset({"claim", "intention", "entity", *FORMS})
#: A source that is from no room of `$rooms`, or of a kind in `$kinds`, wherever a lineage holds it.
_CLOSED_SOURCE = (
    'strict $.** ? (@.type() == "array" && @[0].type() == "string" && ('
    '@[0] == $kinds[*] || (@[2].type() == "string" && !(@[2] == $rooms[*]))))')
FAULTS: tuple[type[Exception], ...] = (
    sa.exc.SQLAlchemyError, *DRIVER_FAULTS, TimeoutError, RetrievalUnavailableError)


def exposures(session: _MemberSession) -> tuple[str, ...]:
    return ("external",) if session.scope.outside else ("external", "location")


def may_be_read(session: _MemberSession) -> sa.ColumnElement[bool]:
    """Whether a claim is of a part a page holds, and no belief about somebody else."""
    c = CLAIM.c
    return sa.and_(c.part.in_(sorted(SENT_PARTS)), sa.or_(
        c.part == "situation", c.identities.contained_by(sorted(session.scope.viewer_ids))))


def _rooms(session: _MemberSession) -> list[str]:
    return sorted(session.scope.clearance.rooms | session.scope.clearance.told)


def closed_source(session: _MemberSession, lineage: Any) -> sa.ColumnElement[bool]:
    """Whether a row was drawn from a room that is closed, or from what never leaves Nora."""
    asked = {"rooms": _rooms(session), "kinds": [PLAY, PRESENCE] if session.scope.outside else []}
    return sa.func.jsonb_path_exists(
        lineage, sa.cast(sa.literal(_CLOSED_SOURCE), JSONPATH), sa.cast(asked, JSONB))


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
            rows, cut = await heads(session, ids)
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except FAULTS:
        return GraphReadResult("partial", cause="statement_failed")
    return GraphReadResult(
        "partial" if cut else "ok", tuple({row.graph_id: row for row in rows.values()}.values()),
        cause=REVISIONS_UNREAD if cut else None)


async def heads(
    session: _MemberSession, ids: tuple[str, ...],
) -> tuple[dict[str, GraphRow], bool]:
    """What each of `ids` is now, in their order, where the member may see it, and whether one has
    more versions than are followed."""
    opened = await session._open(ids, "structure")
    current, cut = await advance_revisions(session, {row.graph_id: row for row, _ in opened})
    found = await _as_found(session, current)
    return {key: found[key] for key in ids if key in found}, cut


def _ends_given(session: _MemberSession) -> Iterator[sa.ColumnElement[bool]]:
    """That neither end of a link is a row no query gives, as far as the ends' own tables tell."""
    # So versions that gave way, or what is no holding, never fill the links that are examined.
    c, n, t, r = CLAIM.c, INTENTION.c, ENTITY.c, REGISTRY.c
    stands = sa.or_(c.state.in_(("live", "awaiting_weighing")),
                    sa.and_(c.state == "retired", c.part == "situation"))
    for table, given in (
        (CLAIM, sa.and_(stands, may_be_read(session))),
        (INTENTION, n.state.in_(("open",) if session.scope.outside else ("open", "ended"))),
        (ENTITY, sa.and_(t.state == "admitted", t.pointer_kind.is_(None))),
        (REGISTRY, sa.and_(r.state == "live", r.table_name.in_(sorted(GIVEN)))),
    ):
        yield ~sa.exists(sa.select(table.c.id).where(
            table.c.unit == EDGE.c.unit, table.c.id.in_((EDGE.c.src_id, EDGE.c.dst_id)),
            sa.not_(given)).correlate(EDGE))


def _links(
    session: _MemberSession, keys: Collection[str], skip: int, size: int | None,
) -> sa.Select[Any]:
    """Of each of `keys` its links after the first `skip`, the newest first."""
    # The evidence a row cites comes after all else it is joined to.
    # ponytail: all links of a row are sorted, which is well for the hundreds one has; a person, who
    # has very many, is an internal row and no start.
    c = EDGE.c
    start = sa.func.unnest(sa.bindparam(None, [*keys], ARRAY(sa.Text))).table_valued(
        sa.column("key", sa.Text)).render_derived(name="walked_keys")
    links = sa.select(c.id).where(
        c.unit == session.unit, sa.or_(c.src_id == start.c.key, c.dst_id == start.c.key),
        c.type.in_(WALKED), c.state == "live", c.exposure.in_(exposures(session)),
        sa.or_(c.origin_room.is_(None), c.origin_room.in_(_rooms(session))),
        not_about_sighting(c), *_ends_given(session), ~closed_source(session, c.lineage),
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
        seen: Collection[str], places: int,
    ) -> None:
        self._session, self._starts, self._seen = session, starts, seen
        self._places = places
        self._steps: dict[str, dict[str, GraphStep]] = {row: {} for row in rows}
        self._given = Counter[str]()
        self.stop: GraphStop | None = None

    async def read(self) -> None:
        """Follow the links of every start: all of each by itself, or until that one has led to
        more than there are places, or has more that are given than are followed of one."""
        session, conn = self._session, self._session._conn
        await session.begin_scan()
        found = (await conn.execute(_links(session, tuple(self._starts), 0, _AT_ONCE))).all()
        await self._take(found)
        read = Counter(key for key, _ in found)
        for key in self._starts:
            if read[key] < _AT_ONCE or self._full(key):
                continue
            await session.begin_scan()
            async with conn.stream(_links(session, (key,), _AT_ONCE, None)) as links:
                async for step in links.partitions(_STEP):
                    await self._take(step)
                    if self._full(key):
                        break
                    await session.begin_scan()

    def _full(self, key: str) -> bool:
        start = self._starts[key]
        return len(self._steps[start]) > self._places or self._given[start] > LINKS_FOLLOWED

    async def _take(self, found: Sequence[Any]) -> None:
        """Admit the links `found`, each with the start it is of, and both its ends."""
        session, ids = self._session, tuple(dict.fromkeys(link for _, link in found))
        session.know_tables(dict.fromkeys(ids, "edge"))
        admitted, ends = await session._admit_with_endpoints(ids)
        links = session._structural_rows(admitted)
        rows = await _as_found(session, {
            key: row for key, row in session._structural_rows(ends).items()
            if key not in self._starts})
        for key, link in found:
            if link in links and (edge := links[link].edge) is not None:
                self._follow(key, edge, rows)

    def _follow(self, key: str, edge: GraphEdge, rows: Mapping[str, GraphRow]) -> None:
        start = self._starts[key]
        row = rows.get(edge.target if edge.source == key else edge.source)
        if row is None or self._given[start] > LINKS_FOLLOWED:
            return
        self._given[start] += 1
        if self._given[start] > LINKS_FOLLOWED:
            self.stop = GraphStop("edges", "candidates")
        elif row.graph_id not in self._seen:
            ends = (start, row.graph_id) if edge.source == key else (row.graph_id, start)
            self._steps[start].setdefault(row.graph_id, GraphStep(
                start, GraphEdge(*ends, edge.type), row))

    def by_turns(self) -> tuple[GraphStep, ...]:
        """The first new row of each start before the second of any."""
        turns = [(turn, step) for steps in self._steps.values()
                 for turn, step in enumerate(steps.values())]
        return tuple(step for _, step in sorted(turns, key=lambda one: one[0]))


async def around(
    session: _MemberSession, rows: tuple[str, ...], seen: Collection[str], places: int,
) -> GraphReadResult[GraphStep]:
    """The rows one link away from `rows` that are not `seen`: all of them, or more than fit in
    `places`. Each start gives its first before any gives its second. Where the time is over first,
    it was not read, for nobody knows what was missed."""
    try:
        async with session.apart():
            starts = {**dict.fromkeys(rows), **await _told_as(session, rows)}
            walk = _Around(session, rows, {
                key: told or key for key, told in starts.items()}, seen, places)
            await walk.read()
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except FAULTS:
        return GraphReadResult("partial", cause="statement_failed")
    return GraphReadResult("ok", walk.by_turns(), walk.stop)
