"""The entities of a unit by what they are called: to name them, to join a talk, picture or post to
them, and to find what else names the same."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.room import _WRAPPERS
from nora.domain.media import HANDLE_CHARS
from nora.infra.sql.activity_schema import COPLAY, EVENT, SESSION
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_SEARCH,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_rows import _entity_has_successor
from nora.memory.domain.admission_proposals import RowFacts
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RETRIEVAL_TIMEOUT_SECONDS, ReadingRoom

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine import SqlGraphQueryEngine
    from nora.memory.adapters.query_engine_session import SqlGraphRead


def _key(name: Any) -> Any:
    """A name without its case, its quotes and the width of its spaces."""
    bare = sa.func.btrim(name, _WRAPPERS)
    return sa.func.lower(sa.func.btrim(sa.func.regexp_replace(bare, "[\\s\u3000]+", " ", "g")))


#: Of the kinds, those that meet by name: no member, and nobody who is an acquaintance.
_MEET_BY_NAME = (
    ENTITY.c.pointer_kind.is_(None),
    sa.func.strpos(sa.cast(ENTITY.c.lineage, sa.Text), ENTITY.c.id) == 0)


def _called(unit: str, *which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """The current entities of a unit that meet by name, once for each of their names."""
    n = ENTITY.c
    name = sa.func.unnest(sa.func.array_prepend(n.name, n.aliases)).column_valued(
        "called", joins_implicitly=True)
    return sa.select(n.id, _key(name).label("key")).where(
        n.unit == unit, n.state == "admitted", n.exposure != "operator",
        *_MEET_BY_NAME, visible_to_reads(ENTITY), ~_entity_has_successor(ENTITY), _key(name) != "",
        *which)


class SqlEntitiesToName:
    def __init__(
        self, engine: AsyncEngine, reads: SqlGraphQueryEngine,
        rows: Callable[[str, frozenset[str]], Awaitable[Mapping[str, RowFacts]]],
    ) -> None:
        self._engine, self._reads, self.rows = engine, reads, rows

    async def to_name(
        self, room: ReadingRoom, came_in: tuple[str, ...], now: datetime,
    ) -> Mapping[str, str]:
        size = max(1, len(came_in))
        s, e, m, p = GRAPH_SEARCH.c, EDGE.c, MESSAGES.c, MEDIA_ITEM.c
        budget = GraphReadBudget(size, size, 1, 4 * size, size, RETRIEVAL_TIMEOUT_SECONDS)
        async with self._reads.open_audience(
            room, frozenset(), GraphReadTime(now), budget,
        ) as read:
            opened = (await read.open_rows(came_in, projection="structure")).values
            talks = await exchange_rows(read, tuple(
                row.graph_id for row in opened if row.source == "messages"))
            held = {row.graph_id for row in (*talks.values(), *(
                row for row in opened
                if row.source in ("graph_exchange", "media_item", "social_item")))}
            named = sa.exists().where(
                e.unit == s.unit, e.src_id == s.graph_id, e.type == "about", e.state == "live",
                e.basis == "inferred", e.asserted_at >= s.asserted_at)
            sticker = sa.exists().where(
                p.unit == s.unit, p.graph_id == s.graph_id, m.id == p.message_id,
                sa.func.strpos(m.body, sa.literal("[sticker ") + sa.func.left(
                    p.sha256, HANDLE_CHARS)) > 0)
            return dict((await read._conn.execute(sa.select(s.graph_id, s.text).where(
                s.unit == read.unit, s.graph_id.in_(held), s.state == "live", ~named, ~sticker,
            ).order_by(sa.func.coalesce(s.occurred_at, s.asserted_at).desc(), s.graph_id),
            )).tuples().all())

    async def held(
        self, like: RowFacts,
    ) -> Sequence[tuple[str, str, Sequence[str] | None, Sequence[str]]]:
        n, e = ENTITY.c, EDGE.c
        these = _called(
            like.unit, n.origin_room.is_not_distinct_from(like.origin_room),
            n.exposure == like.exposure, n.lineage == sa.cast(like.lineage.to_json(), JSONB),
        ).with_only_columns(n.id)
        async with self._engine.connect() as conn:
            return (await conn.execute(sa.select(
                n.id, n.name, n.aliases, sa.func.array_agg(e.src_id),
            ).select_from(ENTITY.outerjoin(EDGE, sa.and_(
                e.unit == n.unit, e.dst_id == n.id, e.type == "about", e.state == "live",
            ))).where(n.unit == like.unit, n.id.in_(these)).group_by(
                n.id, n.name, n.aliases, n.asserted_at,
            ).order_by(sa.func.count(e.id).desc(), n.asserted_at, n.id))).tuples().all()


def _naming_alike(
    read: SqlGraphRead, source: str, rooms: Collection[str] | None, cap: int,
) -> sa.Select[Any]:
    """For each entity `source` names, the newest that names it or another by a name of it."""
    n, e, r, s, p = ENTITY.c, EDGE.c, REGISTRY.c, GRAPH_SEARCH.c, SESSION.c
    unit, until = read.unit, read._time.event_ceiling
    own = EDGE.alias("own").c
    # What a reader may not know takes no place. Clearance then judges what is left.
    here = sa.true() if rooms is None else sa.or_(
        n.origin_room.is_(None), n.origin_room.in_(sorted(rooms)))
    title = sa.select(p.title).join(EDGE, sa.and_(e.unit == p.unit, e.src_id == p.graph_id)).where(
        e.unit == unit, e.dst_id == n.id, e.type == "about", p.activity == "playing",
    ).limit(1).correlate(ENTITY).scalar_subquery()
    # Code made the row of a game, and only the play about it says what it is called.
    games = sa.select(n.id, _key(title)).where(
        n.unit == unit, n.pointer_kind == "source", n.pointer_ref.startswith('["activity"'))
    called = _called(unit, here).union_all(games).cte("called")
    mine = called.alias("mine")

    def held(edge: Any) -> sa.ColumnElement[bool]:
        there = sa.true() if until is None else (
            sa.func.coalesce(edge.occurred_at, edge.asserted_at) <= until)
        return sa.and_(edge.unit == unit, edge.type == "about", edge.state == "live", there)

    alike = sa.select(own.id.label("own"), called.c.id.label("entity")).distinct().where(
        held(own), own.src_id == source, own.dst_id == mine.c.id, mine.c.key == called.c.key,
    ).cte("alike")
    at = sa.func.coalesce(s.occurred_at, e.occurred_at, e.asserted_at)
    play = sa.func.coalesce(r.table_name, "").in_((EVENT.name, SESSION.name, COPLAY.name))
    links = sa.select(
        alike.c.own, e.id.label("edge"), e.src_id.label("by"), at.label("at"), play.label("play"),
        sa.func.row_number().over(
            partition_by=(alike.c.own, play), order_by=(at.desc(), e.id)).label("place"),
    ).join(EDGE, sa.and_(held(e), e.dst_id == alike.c.entity, e.src_id != source)).join(
        REGISTRY, sa.and_(r.unit == e.unit, r.id == e.src_id),
    ).outerjoin(GRAPH_SEARCH, sa.and_(s.unit == e.unit, s.graph_id == e.src_id)).where(
        r.state == "live", r.kind.in_(("item", "aggregate")),
    ).subquery()
    return sa.select(links).where(links.c.place <= cap).order_by(links.c.at.desc(), links.c.by)


async def naming_alike(read: SqlGraphRead, source: str, cap: int) -> list[str]:
    """What else names the entities `source` names, the newest first, as far as this reader may know
    of both and of each link. Of the play of a game only the last is told."""
    rooms = None if read._audience is None else read._audience.scope.search_rooms
    found = (await read._conn.execute(_naming_alike(read, source, rooms, cap).limit(
        read._budget.rows))).all()
    links, _ = await read._admit_with_endpoints(tuple({
        key for row in found for key in (row.own, row.edge)}))
    named = [row for row in found if row.own in links and row.edge in links]
    last = next((row.by for row in named if row.play), None)
    return list(dict.fromkeys(row.by for row in named if not row.play or row.by == last))
