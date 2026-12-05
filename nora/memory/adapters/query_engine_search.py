"""Generate bounded live candidates for the graph engine."""

from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import EMBEDDING_INDEXED_DIMENSIONS
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS, GraphReadTime
from nora.memory.domain.retrieval import RetrievalScope

# Keep enough initial breadth for a bounded candidate list even when some rows
# fail scope. A larger request can spend more, up to pgvector's supported cap.
_MIN_HNSW_BREADTH = 64
_MAX_HNSW_BREADTH = 1000
# Bound iterative work by the request, independently of unrelated table growth.
_HNSW_SCAN_LIMIT = 96

def _ann_settings(candidates: int) -> dict[str, str]:
    breadth = min(_MAX_HNSW_BREADTH, max(_MIN_HNSW_BREADTH, 2 * candidates))
    return {
        "hnsw.ef_search": str(breadth),
        "hnsw.iterative_scan": "relaxed_order",
        "hnsw.max_scan_tuples": str(max(_HNSW_SCAN_LIMIT, breadth)),
    }


def _search_scope(
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
) -> tuple[Any, ...]:
    s = GRAPH_SEARCH.c
    filters: list[Any] = [s.unit == unit, s.table_name.is_not(None)]
    if time.event_ceiling is not None:
        filters.append(sa.func.coalesce(s.occurred_at, s.asserted_at) <= time.event_ceiling)
    if audience is not None:
        filters.append(s.exposure != "operator")
        if audience.audience_complete:
            filters.append(~s.excluded_identities.overlap(sorted(audience.audience)))
        else:
            filters.append(sa.func.cardinality(s.excluded_identities) == 0)
        if audience.search_rooms is not None:
            filters.extend(_room_lineage_scope(audience))
    return tuple(filters)


def _room_lineage_scope(audience: RetrievalScope) -> tuple[Any, ...]:
    s = GRAPH_SEARCH.c
    room = sa.func.nora_graph_lineage_room(s.lineage)
    permitted = (audience.search_rooms or frozenset()) | {""}
    dm_exceptions = audience.search_dm_rooms - permitted
    if not dm_exceptions:
        return (room.in_(sorted(permitted)),)
    return (
        sa.or_(
            room.in_(sorted(permitted)),
            sa.and_(
                room.in_(sorted(dm_exceptions)), s.table_name == "claim",
                s.origin_room.in_(sorted(audience.search_dm_rooms)),
            ),
        ),
    )


async def lexical_ids(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    query: str,
    candidates: int,
) -> tuple[tuple[str, ...], bool]:
    ranked = (await conn.execute(lexical_candidates(unit, time, audience, query, candidates))).all()
    return tuple(row.graph_id for row in ranked if row.matches)[:candidates], len(
        ranked
    ) > candidates


def lexical_candidates(
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    query: str,
    candidates: int,
) -> sa.Select[Any]:
    """Rank the bounded ranges reached through the reader's scope keys."""
    s = GRAPH_SEARCH.c
    eligibility = _search_scope(unit, time, audience)
    order = (s.exposure, s.origin_room, s.occurred_at, s.graph_id)
    if audience is None or audience.search_rooms is None:
        sample = sa.select(s.graph_id, s.text, sa.true().label("eligible")).where(
            *eligibility,
        ).order_by(*order).limit(candidates + 1)
    else:
        keys = _lineage_room_keys(audience)
        room = sa.func.nora_graph_lineage_room(s.lineage)
        part = sa.select(s.text, *order, sa.and_(*eligibility).label("eligible")).where(
            s.unit == unit, room == keys.c.room, s.table_name.is_not(None),
        ).order_by(*order).limit(candidates + 1).lateral()
        sample = sa.select(part.c.graph_id, part.c.text, part.c.eligible).select_from(
            keys.join(part, sa.true()),
        ).order_by(part.c.exposure, part.c.origin_room, part.c.occurred_at, part.c.graph_id).limit(
            candidates + 1,
        )
    scoped = sample.cte("scoped_lexical_candidates").prefix_with(
        "MATERIALIZED", dialect="postgresql",
    )
    return sa.select(
        scoped.c.graph_id,
        (scoped.c.eligible & scoped.c.text.bool_op("%")(query)).label("matches"),
    ).order_by(scoped.c.text.op("<->")(query), scoped.c.graph_id)


def _lineage_room_keys(audience: RetrievalScope) -> sa.TableValuedAlias:
    origins = sorted((audience.search_rooms or frozenset()) | audience.search_dm_rooms | {""})
    keys = sa.bindparam("scope_rooms", origins, type_=ARRAY(sa.Text))
    return sa.func.unnest(keys).table_valued("room").render_derived(name="scope_rooms")


async def vector_ids(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    model: str,
    vector: list[float],
    candidates: int,
) -> tuple[tuple[str, ...], bool]:
    s = GRAPH_SEARCH.c
    model_rows = (s.embedding_model == model, s.embedding.is_not(None))
    eligibility = _search_scope(unit, time, audience)
    scoped = await _exact_vector_scope(
        conn, (s.unit == unit, *model_rows), eligibility, vector, audience,
    )
    if scoped is not None:
        return scoped, False
    approximate = await _approximate_vector_ids(
        conn, (*model_rows, *eligibility), vector, candidates,
    )
    return approximate, True


async def _approximate_vector_ids(
    conn: AsyncConnection, filters: tuple[Any, ...], vector: list[float], candidates: int,
) -> tuple[str, ...]:
    # Filtering follows index exploration, so breadth exceeds the returned work cap.
    settings = _ann_settings(candidates)
    if settings:
        await conn.execute(sa.select(*(
            sa.func.set_config(name, value, True) for name, value in settings.items()
        )))
    dimensions = EMBEDDING_INDEXED_DIMENSIONS
    s = GRAPH_SEARCH.c
    short = sa.cast(
        sa.func.subvector(
            s.embedding,
            sa.literal_column("1"),
            sa.literal_column(str(dimensions)),
        ),
        HALFVEC(dimensions),
    )
    nearest = (
        sa.select(s.graph_id, s.embedding)
        .where(*filters)
        .order_by(short.cosine_distance(vector[:dimensions]))
        .limit(candidates)
        .cte("ann_vector_candidates")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    return tuple(
        await conn.scalars(
            sa.select(nearest.c.graph_id).order_by(
                nearest.c.embedding.cosine_distance(vector),
                nearest.c.graph_id,
            )
        )
    )


async def _exact_vector_scope(
    conn: AsyncConnection, embedding: tuple[Any, ...], eligibility: tuple[Any, ...],
    vector: list[float],
    audience: RetrievalScope | None,
) -> tuple[str, ...] | None:
    s = GRAPH_SEARCH.c
    room = sa.func.nora_graph_lineage_room(s.lineage)
    eligible = sa.and_(*eligibility).label("eligible")
    stream = sa.select(s.graph_id, s.embedding, eligible).where(*embedding)
    limit = EXACT_VECTOR_SCOPE_ROWS + 1
    if audience is None or audience.search_rooms is None:
        sample = stream.order_by(room, s.graph_id).limit(limit)
    else:
        origins = sorted(audience.search_rooms | audience.search_dm_rooms | {""})
        room_keys = sa.bindparam("scope_rooms", origins, type_=ARRAY(sa.Text))
        keys = sa.func.unnest(room_keys).table_valued("room").render_derived(name="scope_rooms")
        # Seek the index separately for each permitted key. The outer limit
        # counts keys before eligibility so denials cannot grow this work.
        part = stream.where(room == keys.c.room).order_by(s.graph_id).limit(limit).lateral()
        sample = sa.select(part.c.graph_id, part.c.embedding, part.c.eligible).select_from(
            keys.join(part, sa.true()),
        ).limit(limit)
    scope = sample.cte("vector_scope_sample").prefix_with("MATERIALIZED", dialect="postgresql").c
    # The overflow probe touches the bounded keys without scoring their full vectors.
    score = sa.case(
        ((sa.func.count().over() <= EXACT_VECTOR_SCOPE_ROWS) & scope.eligible,
         scope.embedding.cosine_distance(vector)),
    )
    rows = (await conn.execute(
        sa.select(scope.graph_id, scope.eligible).order_by(score, scope.graph_id)
    )).all()
    if len(rows) > EXACT_VECTOR_SCOPE_ROWS:
        return None
    return tuple(row.graph_id for row in rows if row.eligible)
