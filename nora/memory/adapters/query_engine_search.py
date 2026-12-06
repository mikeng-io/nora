"""Generate bounded live candidates for the graph engine."""

from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import EMBEDDING_INDEXED_DIMENSIONS
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import (
    EXACT_VECTOR_SCOPE_ROWS,
    LEXICAL_SCOPE_ROWS,
    GraphReadTime,
)
from nora.memory.domain.retrieval import RetrievalScope

# Keep enough initial breadth for a bounded candidate list even when some rows
# fail scope. A larger request can spend more, up to pgvector's supported cap.
_MIN_HNSW_BREADTH = 64
_MAX_HNSW_BREADTH = 1000
# Bound iterative work by the request, independently of unrelated table growth.
_HNSW_SCAN_LIMIT = 96
ROOM_KEY_READY = sa.text("""
    SELECT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('graph_search') AND conname = 'ck_graph_search_lineage_room'
          AND convalidated
    )
""")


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
    room = s.lineage_room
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
) -> tuple[tuple[str, ...], bool]:
    scope = _lexical_key_count(unit, time, audience)
    ranked = lexical_candidates(unit, time, audience, query, scope=scope).order_by(None)
    matches = ranked.subquery("scoped_lexical_candidates")
    ids = sa.select(sa.func.array_agg(aggregate_order_by(
        matches.c.graph_id, matches.c.similarity.desc(), matches.c.graph_id,
    ))).scalar_subquery()
    result = (await conn.execute(sa.select(scope.c.size, ids).where(sa.text("""
        EXISTS (SELECT 1 FROM pg_index
            WHERE indexrelid = to_regclass('idx_graph_search_lexical_room_time')
              AND indrelid = to_regclass('graph_search')
              AND indisvalid AND indisready AND indislive)
    """)))).one_or_none()
    if result is None:
        raise GraphReadError("lexical_room_index_unavailable")
    count, ranked_ids = result
    exceeded = count > LEXICAL_SCOPE_ROWS
    if exceeded and (audience is None or audience.search_rooms is None):
        raise GraphReadError("lexical_all_rooms_index_unavailable")
    return tuple(ranked_ids or ()), exceeded


def _lexical_key_count(
    unit: str, time: GraphReadTime, audience: RetrievalScope | None,
) -> sa.CTE:
    s = GRAPH_SEARCH.c
    limit = LEXICAL_SCOPE_ROWS + 1
    if audience is not None and audience.search_rooms is not None:
        stream = _newest_lexical_scope(unit, time, audience, (s.graph_id,), limit=limit)
    else:
        event_time = sa.func.coalesce(s.occurred_at, s.asserted_at).label("event_time")
        stream = _lexical_range(unit, time, (s.graph_id, event_time)).order_by(
            s.lineage_room, event_time.desc(), s.graph_id,
        ).limit(limit)
    keys = stream.subquery("lexical_keys")
    sample = sa.type_coerce(sa.func.array_agg(aggregate_order_by(
        keys.c.graph_id, keys.c.event_time.desc(), keys.c.graph_id,
    )), ARRAY(sa.Text))
    return sa.select(sa.func.count().label("size"), sample.label("sample_ids")).cte(
        "lexical_scope_count",
    ).prefix_with("MATERIALIZED", dialect="postgresql")


def lexical_candidates(
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    query: str,
    *,
    scope: sa.CTE | None = None,
) -> sa.Select[Any]:
    """Rank text after fetching only the keys in the scope's newest prefix."""
    s = GRAPH_SEARCH.c
    if scope is None:
        scope = _lexical_key_count(unit, time, audience)
    sample = sa.select(scope.c.sample_ids[1:LEXICAL_SCOPE_ROWS])
    if audience is None or audience.search_rooms is None:
        sample = sample.where(scope.c.size <= LEXICAL_SCOPE_ROWS)
    # A single array seek over these keys avoids scanning the heap and sorting
    # the whole scope to find its prefix, or descending the primary key per row.
    ids = sa.cast(sample.scalar_subquery(), ARRAY(sa.Text))
    similarity = sa.func.similarity(s.text, query).label("similarity")
    return sa.select(s.graph_id, similarity).where(
        s.unit == unit, s.graph_id == sa.any_(ids),
        sa.case((sa.and_(*_search_scope(unit, time, audience)), s.text.bool_op("%")(query)),
                else_=sa.false()),
    ).order_by(similarity.desc(), s.graph_id)


def _lexical_range(unit: str, time: GraphReadTime, columns: tuple[Any, ...]) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    stream = sa.select(*columns).where(s.unit == unit, s.table_name.is_not(None))
    if time.event_ceiling is not None:
        stream = stream.where(sa.func.coalesce(s.occurred_at, s.asserted_at) <= time.event_ceiling)
    return stream


def _newest_lexical_scope(
    unit: str, time: GraphReadTime, audience: RetrievalScope, columns: tuple[Any, ...], *,
    limit: int = LEXICAL_SCOPE_ROWS,
) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    event_time = sa.func.coalesce(s.occurred_at, s.asserted_at).label("event_time")
    stream = _lexical_range(unit, time, (*columns, event_time)).order_by(
        event_time.desc(), s.graph_id,
    )
    # Merge the ordered room streams lazily. The prefix costs at most its
    # budget, one lookahead per requested key, and one witness row.
    parts = [
        stream.where(s.lineage_room == key).limit(limit)
        for key in _permitted_room_keys(audience)
    ]
    if len(parts) == 1:
        return parts[0]
    merged = sa.union_all(*parts).subquery("lexical_room_streams")
    return sa.select(*merged.c).order_by(
        merged.c.event_time.desc(), merged.c.graph_id,
    ).limit(limit)


def _permitted_room_keys(audience: RetrievalScope) -> tuple[str, ...]:
    return tuple(sorted((audience.search_rooms or frozenset()) | audience.search_dm_rooms | {""}))


async def vector_ids(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    model: str,
    vector: list[float],
    candidates: int,
) -> tuple[tuple[str, ...], bool, tuple[str, ...]]:
    s = GRAPH_SEARCH.c
    model_rows = (s.embedding_model == model, s.embedding.is_not(None))
    eligibility = _search_scope(unit, time, audience)
    scoped = await _exact_vector_scope(
        conn, unit, model_rows, eligibility, vector, audience, candidates,
    )
    if scoped is not None:
        return scoped[0], False, scoped[1]
    approximate = await _approximate_vector_ids(
        conn, (*model_rows, *eligibility), vector, candidates,
    )
    return approximate, True, ()


async def _approximate_vector_ids(
    conn: AsyncConnection, filters: tuple[Any, ...], vector: list[float], candidates: int,
) -> tuple[str, ...]:
    # Filtering follows index exploration, so breadth exceeds the returned work cap.
    settings = _ann_settings(candidates)
    ready = await conn.scalar(sa.select(sa.true(), *(
        sa.func.set_config(name, value, True) for name, value in settings.items()
    )).where(sa.text("""EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = to_regclass('idx_graph_search_embedding_256')
          AND indrelid = to_regclass('graph_search')
          AND indisvalid AND indisready AND indislive
    )""")))
    if ready is not True:
        raise GraphReadError("vector_index_unavailable")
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
        # Room/model keys are access conditions on the exact path. Keep them
        # as one boolean filter here so a scope index cannot drive a full sort.
        .where(sa.case((sa.and_(*filters), sa.true()), else_=sa.false()))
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
    conn: AsyncConnection, unit: str, model_rows: tuple[Any, ...], eligibility: tuple[Any, ...],
    vector: list[float], audience: RetrievalScope | None, candidates: int,
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    s = GRAPH_SEARCH.c
    # Count the whole key stream because even ineligible keys cost work.
    keys = _ordered_vector_keys(unit, model_rows, audience).subquery()
    count = sa.select(
        sa.func.count().label("size"), sa.func.array_agg(keys.c.graph_id).label("sample_ids"),
    ).cte(
        "vector_scope_count",
    ).prefix_with("MATERIALIZED", dialect="postgresql")
    fits = sa.select(count.c.size <= EXACT_VECTOR_SCOPE_ROWS).scalar_subquery()
    ids = sa.cast(sa.select(count.c.sample_ids).scalar_subquery(), ARRAY(sa.Text))
    distance = s.embedding_prefix.cosine_distance(vector[:EMBEDDING_INDEXED_DIMENSIONS])
    # Fetch prefixes through one primary-key array lookup. The room stream is
    # read only once, and an oversized stream never fetches its prefixes.
    scope = sa.select(
        s.graph_id, sa.and_(*eligibility).label("eligible"), distance.label("distance"),
    ).where(fits, s.unit == unit, s.graph_id == sa.any_(ids)).cte(
        "vector_scope_sample",
    ).prefix_with("MATERIALIZED", dialect="postgresql")
    first = sa.select(scope.c.graph_id).where(scope.c.eligible).order_by(
        scope.c.distance, scope.c.graph_id,
    ).limit(candidates)
    prefix = first.cte("exact_vector_shortlist").prefix_with("MATERIALIZED", dialect="postgresql")
    # Read full vectors only after the bounded prefix shortlist has been selected.
    score = sa.select(s.embedding.cosine_distance(vector).label("distance")).where(
        s.unit == unit, *model_rows, s.graph_id == prefix.c.graph_id,
    ).limit(1).lateral()
    ranked = sa.select(prefix.c.graph_id, score.c.distance).select_from(
        prefix.join(score, sa.true()),
    ).cte("exact_vector_ranks").prefix_with("MATERIALIZED", dialect="postgresql")
    scored = ranked.c.graph_id.is_not(None)
    matches = sa.select(
        scope.c.graph_id, scope.c.eligible, scored.label("ranked"),
        ranked.c.distance.label("full_distance"),
        sa.case((~scored, scope.c.distance)).label("prefix_distance"),
    ).select_from(scope.outerjoin(ranked, scope.c.graph_id == ranked.c.graph_id))
    overflow = sa.select(sa.cast(sa.null(), sa.Text), sa.false(), sa.false(), sa.null(), sa.null())
    result = sa.union_all(matches, overflow.where(~fits)).subquery()
    statement = sa.select(result.c.graph_id, result.c.eligible, result.c.ranked).order_by(
        result.c.full_distance.nulls_last(), result.c.prefix_distance, result.c.graph_id,
    )
    rows = (await conn.execute(statement)).all()
    if rows and rows[0].graph_id is None:
        return None
    return (tuple(row.graph_id for row in rows if row.ranked),
            tuple(row.graph_id for row in rows if row.eligible and not row.ranked))


def _ordered_vector_keys(
    unit: str, model_rows: tuple[Any, ...], audience: RetrievalScope | None,
) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    room = s.lineage_room
    stream = sa.select(s.graph_id).where(s.unit == unit, *model_rows)
    if audience is not None and audience.search_rooms is not None:
        stream = stream.where(room.in_(_permitted_room_keys(audience)))
    return stream.order_by(room, s.graph_id).limit(EXACT_VECTOR_SCOPE_ROWS + 1)


async def rerank_vector_ids(
    conn: AsyncConnection, unit: str, model: str, vector: list[float], ids: tuple[str, ...],
) -> tuple[str, ...]:
    """Read full vectors only for the shortlisted, admitted graph IDs."""
    if not ids:
        return ()
    s = GRAPH_SEARCH.c
    ranked = tuple(await conn.scalars(sa.select(s.graph_id).where(
        s.unit == unit, s.graph_id.in_(ids), s.embedding_model == model, s.embedding.is_not(None),
    ).order_by(s.embedding.cosine_distance(vector), s.graph_id)))
    # A resolved head may have no embedding of its own yet. Keep its prefix
    # position relative to the other unembedded heads.
    return tuple(dict.fromkeys((*ranked, *ids)))
