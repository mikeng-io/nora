"""The things of a unit by what they are called: to name them, to join a talk, picture or post to
them, and to walk between them."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.room import _WRAPPERS
from nora.domain.media import HANDLE_CHARS
from nora.infra.sql.activity_schema import SESSION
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
from nora.memory.adapters.query_engine_rows import GraphReadError, _entity_has_successor
from nora.memory.domain.admission_proposals import RowFacts
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow
from nora.memory.domain.retrieval import RETRIEVAL_TIMEOUT_SECONDS, ReadingRoom

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine import SqlGraphQueryEngine
    from nora.memory.adapters.query_engine_session import SqlGraphRead


def _key(name: Any) -> Any:
    """A name without its case, its quotes and the width of its spaces."""
    bare = sa.func.btrim(name, _WRAPPERS)
    return sa.func.lower(sa.func.btrim(sa.func.regexp_replace(bare, "[\\s\u3000]+", " ", "g")))


def _called(unit: str, *which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """The current things of a unit, once for each of their names. A person is none."""
    n = ENTITY.c
    name = sa.func.unnest(sa.func.array_prepend(n.name, n.aliases)).column_valued(
        "called", joins_implicitly=True)
    return sa.select(n.id, _key(name).label("key")).where(
        n.unit == unit, n.state == "admitted", n.exposure != "operator",
        n.pointer_kind.is_(None), sa.func.strpos(sa.cast(n.lineage, sa.Text), n.id) == 0,
        visible_to_reads(ENTITY), ~_entity_has_successor(ENTITY), _key(name) != "", *which)


class SqlThingsToName:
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


def _alike(
    unit: str, things: tuple[str, ...], rooms: Collection[str] | None, until: datetime | None,
    cap: int,
) -> sa.Select[Any]:
    """The newest that names one of `things`, or another thing of the unit by a name of it."""
    n, e, r, s, p = ENTITY.c, EDGE.c, REGISTRY.c, GRAPH_SEARCH.c, SESSION.c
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
    alike = sa.select(mine.c.id.label("thing"), called.c.id.label("other")).distinct().where(
        mine.c.id.in_(things), mine.c.key == called.c.key).cte("alike")
    at = sa.func.coalesce(s.occurred_at, e.occurred_at, e.asserted_at)
    play = sa.func.coalesce(r.table_name, "") == "activity_session"
    links = sa.select(
        alike.c.thing, alike.c.other, e.id.label("edge"), e.src_id.label("by"),
        play.label("play"), sa.func.row_number().over(
            partition_by=(alike.c.thing, play), order_by=(at.desc(), e.id)).label("place"),
    ).join(EDGE, sa.and_(e.unit == unit, e.dst_id == alike.c.other)).join(
        REGISTRY, sa.and_(r.unit == e.unit, r.id == e.src_id),
    ).outerjoin(GRAPH_SEARCH, sa.and_(s.unit == e.unit, s.graph_id == e.src_id)).where(
        e.type == "about", e.state == "live", r.state == "live",
        r.kind.in_(("item", "aggregate")), *(() if until is None else (at <= until,)),
    ).subquery()
    return sa.select(links).where(links.c.place <= cap).order_by(links.c.place)


async def read_alike(
    read: SqlGraphRead, things: tuple[str, ...], cap: int,
) -> tuple[Mapping[str, set[str]], dict[str, GraphRow]]:
    """Where the walk goes on from each of `things`: to what names it or another thing of its name,
    and to that one, as far as this reader may know of both."""
    if read._closed:
        raise GraphReadError("snapshot_closed")
    if read._time.system_at is not None:
        return {}, {}
    rooms = None if read._audience is None else read._audience.scope.search_rooms
    async with asyncio.timeout_at(read._deadline):
        found = (await read._conn.execute(_alike(
            read.unit, things, rooms, read._time.event_ceiling, cap,
        ).limit(min(read._budget.rows, read._budget.edges // 2)))).all()
        links, ends = await read._admit_with_endpoints(tuple({row.edge for row in found}))
    onward: dict[str, set[str]] = defaultdict(set)
    for row in found:
        # That a game is played here shows only to whoever may know of some play of it.
        if row.edge in links:
            onward[row.thing].update((row.other,) if row.play else (row.other, row.by))
    return onward, read._structural_rows(ends)
