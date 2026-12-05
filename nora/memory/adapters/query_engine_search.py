"""Generate bounded live candidates for the graph engine."""

from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import EMBEDDING_INDEXED_DIMENSIONS
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.retrieval import RetrievalScope

_MIN_HNSW_BREADTH = 96
_MAX_HNSW_BREADTH = 1000
_SCOPED_VECTOR_RESERVE = 8


def _ann_settings(candidates: int) -> dict[str, str]:
    breadth = min(_MAX_HNSW_BREADTH, max(_MIN_HNSW_BREADTH, 2 * candidates))
    return {"hnsw.ef_search": str(breadth), "hnsw.iterative_scan": "off"}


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
    return tuple(filters)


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
    """Rank only the bounded range reached by the search scope index."""
    s = GRAPH_SEARCH.c
    scoped = (
        sa.select(s.graph_id, s.text)
        .where(*_search_scope(unit, time, audience))
        .order_by(s.exposure, s.origin_room, s.occurred_at, s.graph_id)
        .limit(candidates + 1)
        .cte("scoped_lexical_candidates")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    return sa.select(
        scoped.c.graph_id,
        scoped.c.text.bool_op("%")(query).label("matches"),
    ).order_by(scoped.c.text.op("<->")(query), scoped.c.graph_id)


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
    # Filtering follows index exploration, so breadth exceeds the returned work cap.
    settings = _ann_settings(candidates)
    if settings:
        await conn.execute(sa.select(*(
            sa.func.set_config(name, value, True) for name, value in settings.items()
        )))
    dimensions = EMBEDDING_INDEXED_DIMENSIONS
    reserve = min(_SCOPED_VECTOR_RESERVE, (candidates - 1) // 3)
    ann_budget = candidates - reserve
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
        .where(
            *_search_scope(unit, time, audience),
            s.embedding_model == model,
            s.embedding.is_not(None),
        )
        .order_by(short.cosine_distance(vector[:dimensions]))
        .limit(ann_budget + 1)
        .cte("ann_vector_candidates")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    # Confirm a small scoped sample as well as the approximate index results.
    # Re-rank both sets against the full vector before applying the read cap.
    picks = sa.select(nearest.c.graph_id, nearest.c.embedding)
    if reserve:
        scoped = (
            sa.select(s.graph_id, s.embedding, s.embedding_model)
            .where(*_search_scope(unit, time, audience))
            .order_by(s.exposure, s.origin_room, s.occurred_at, s.graph_id)
            .limit(reserve)
            .cte("scoped_vector_candidates")
            .prefix_with("MATERIALIZED", dialect="postgresql")
        )
        combined = picks.union_all(sa.select(scoped.c.graph_id, scoped.c.embedding).where(
            scoped.c.graph_id.not_in(sa.select(nearest.c.graph_id)),
            scoped.c.embedding_model == model,
            scoped.c.embedding.is_not(None),
        )).subquery()
    else:
        combined = picks.subquery()
    ids = tuple(
        await conn.scalars(
            sa.select(combined.c.graph_id).order_by(
                combined.c.embedding.cosine_distance(vector),
                combined.c.graph_id,
            )
        )
    )
    remaining = candidates - len(ids)
    if remaining <= 0:
        return ids[:candidates], True
    unexamined = await _vector_scope_unexamined(conn, unit, time, audience, model, ids, remaining)
    return ids, unexamined


async def _vector_scope_unexamined(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    model: str,
    ids: tuple[str, ...],
    remaining: int,
) -> bool:
    s = GRAPH_SEARCH.c
    probe = (
        sa.select(s.graph_id, s.embedding_model, s.embedding.is_not(None).label("embedded"))
        .where(*_search_scope(unit, time, audience), s.graph_id.not_in(ids))
        .order_by(s.exposure, s.origin_room, s.occurred_at, s.graph_id)
        .limit(remaining + 1)
    )
    rows = (await conn.execute(probe)).all()
    return len(rows) > remaining or any(
        row.embedded and row.embedding_model == model for row in rows
    )
