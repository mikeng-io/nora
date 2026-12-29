"""Check seed orders and distinguish a saturated retrieval from a walk with room."""

from unittest.mock import patch

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory.adapters import query_engine_search
from nora.memory.adapters.query_engine_search import _permitted_room_keys
from nora.memory.adapters.retrieval_store import _EngineRetrieval
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS, LEXICAL_SCOPE_ROWS
from tests.fixtures.graph_query_word_oracle import word_oracle


async def check_seed_walk_budget(engine, invoke, unit, model, *, linked=None):
    calls, seeds, remaining = [], {}, {}
    walk_frontiers, fresh_reads = [], []
    retrieve = RetrievalService.retrieve
    lexical, vector = _EngineRetrieval.lexical, _EngineRetrieval.vector
    exact = _EngineRetrieval.resolve_exact_seeds
    walk = _EngineRetrieval.walk_frontier
    fresh = _EngineRetrieval.fresh_items
    ann = query_engine_search._approximate_vector_ids

    async def capture_retrieval(self, room, anchors, bounds, **kwargs):
        result = await retrieve(self, room, anchors, bounds, **kwargs)
        calls.append((anchors, bounds, result))
        return result

    async def capture_exact(self, graph_ids):
        result = await exact(self, graph_ids)
        seeds["exact"] = result
        return result

    async def capture_lexical(self, query):
        result = await lexical(self, query)
        seeds["lexical"] = result
        remaining["room_keys"] = _permitted_room_keys(self._read._audience.scope)
        return result

    async def capture_vector(self, embedding):
        result = await vector(self, embedding)
        seeds["vector"] = result
        remaining["embedding"] = embedding
        return result

    async def capture_shortlist(*args, **kwargs):
        ids = await ann(*args, **kwargs)
        # Keep the candidate set and independently compute its exact order.
        remaining["approximate_ids"] = frozenset(ids)
        return ids

    async def capture_walk(self, frontier, seen):
        result = await walk(self, frontier, seen)
        walk_frontiers.append(result)
        return result

    async def capture_fresh(self, distances):
        result = await fresh(self, distances)
        fresh_reads.append(result)
        return result

    with (
        patch.object(RetrievalService, "retrieve", capture_retrieval),
        patch.object(_EngineRetrieval, "resolve_exact_seeds", capture_exact),
        patch.object(_EngineRetrieval, "lexical", capture_lexical),
        patch.object(_EngineRetrieval, "vector", capture_vector),
        patch.object(_EngineRetrieval, "walk_frontier", capture_walk),
        patch.object(_EngineRetrieval, "fresh_items", capture_fresh),
        patch.object(query_engine_search, "_approximate_vector_ids", capture_shortlist),
    ):
        await invoke()

    (anchors, bounds, result), = calls
    lex_ids, vec_ids, lexical_breadth, vector_breadth = await _ranked_seeds(
        engine, unit, model, anchors.query, bounds, remaining,
    )
    assert (seeds["lexical"].ids, seeds["vector"].ids) == (lex_ids, vec_ids), (
        seeds, lex_ids, vec_ids,
    )
    assert seeds["lexical"].cause == ("lexical_breadth" if lexical_breadth else None)
    assert seeds["vector"].cause == ("vector_candidates" if vector_breadth else None)
    ranked = tuple(dict.fromkeys((*seeds["exact"].ids, *_joined(lex_ids, vec_ids))))
    context = result.claims is not None
    if context:
        # What is shown beside the read, and what its links lead to, takes no place of a search.
        elsewhere = {row.graph_id for row in result.claims.rows} | {
            row.graph_id for row in result.rows if row.distance}
        ranked = tuple(key for key in ranked if key not in elsewhere)
    found = tuple(row.graph_id for row in result.rows if not row.distance)
    saturated = len(ranked) > len(found) if context else len(ranked) >= bounds.rows
    if saturated:
        assert len(result.rows) == bounds.rows, result
        assert found == ranked[:len(found) if context else bounds.rows], result
        assert len(found) >= bounds.rows // 2, result
        assert "rows" in result.limits and result.status == "partial", result
        _check_saturated_limits(result, bounds, seeds, ranked, walk_frontiers, fresh_reads)
        if linked is not None:
            assert any(linked in candidate.ids for frontier in walk_frontiers
                       for candidate in frontier.values()), (linked, walk_frontiers)
            shown = {row.graph_id for part in (result, result.claims) if part for row in part.rows}
            assert (linked in shown) is context, (linked, result)
    return result, saturated


def _joined(lex_ids, vec_ids):
    # Reciprocal ranks: a row that both searches found comes before what one alone found there.
    places = {key: [ids.index(key) for ids in (lex_ids, vec_ids) if key in ids]
              for key in (*lex_ids, *vec_ids)}
    return sorted(places, key=lambda key: -sum(1 / (61 + place) for place in places[key]))


async def _ranked_seeds(engine, unit, model, query, bounds, seed_scope):
    s = GRAPH_SEARCH.c
    event = sa.func.coalesce(s.occurred_at, s.asserted_at)
    end = min(bounds.until, bounds.ceiling) if bounds.ceiling is not None else bounds.until
    # The synthetic matches are live and the fixture seeds no revocations.
    # The key window and the scoring order are evaluated directly in SQL.
    scope = sa.select(s.graph_id).where(
        s.unit == unit, s.table_name.is_not(None), event.between(bounds.since, end),
        s.lineage_room.in_(seed_scope["room_keys"]),
    )
    newest = scope.order_by(event.desc(), s.graph_id).limit(LEXICAL_SCOPE_ROWS).cte("newest")
    async with engine.connect() as conn:
        lexical_breadth = await conn.scalar(sa.select(sa.func.count()).select_from(
            scope.limit(LEXICAL_SCOPE_ROWS + 1).subquery(),
        )) > LEXICAL_SCOPE_ROWS
        told = tuple(await conn.scalars(
            sa.select(s.graph_id).join(newest, s.graph_id == newest.c.graph_id).where(
                s.unit == unit, s.exposure != "operator")))
        lexical = await word_oracle(
            conn, query, told, unit=unit, at=bounds.ceiling, slots=bounds.rows + 1)
        model_scope = scope.where(s.embedding_model == model, s.embedding.is_not(None))
        vector_breadth = False
        if "approximate_ids" in seed_scope:
            assert await conn.scalar(sa.select(sa.func.count()).select_from(
                model_scope.limit(EXACT_VECTOR_SCOPE_ROWS + 1).subquery(),
            )) == EXACT_VECTOR_SCOPE_ROWS + 1
            shortlist = seed_scope["approximate_ids"]
            vector_scope = model_scope.where(s.graph_id.in_(shortlist))
            vector_breadth = len(shortlist) < max(2 * bounds.rows, 32)
        else:
            vector_scope = model_scope
        scores = (await conn.execute(vector_scope.add_columns(
            s.embedding.cosine_distance(seed_scope["embedding"]).label("distance"),
        ))).all()
        ranked = sorted(scores, key=lambda row: (row.distance, row.graph_id))
        vector = tuple(row.graph_id for row in ranked[:bounds.rows + 1])
    return lexical, vector, lexical_breadth, vector_breadth


def _check_saturated_limits(result, bounds, seeds, ranked, walk_frontiers, fresh_reads):
    # Derive the service limits in the order it encounters them.
    limits = {}
    cause = None
    selected = {row.graph_id for part in (result, result.claims) if part for row in part.rows}
    if any(key not in selected for key in ranked):
        limits["rows"] = None
    for seed in seeds.values():
        cause = seed.cause or cause
        if seed.outside_window:
            limits["time_window"] = None
    for depth, frontier in enumerate(walk_frontiers):
        for neighbours in frontier.values():
            cause = neighbours.cause or cause
            if neighbours.outside_window:
                limits["time_window"] = None
            if depth == bounds.depth:
                if neighbours.ids:
                    limits["depth"] = None
            elif neighbours.ids:
                if len(neighbours.ids) > bounds.fan_out:
                    limits["fan_out"] = None
                if any(key not in selected for key in neighbours.ids[:bounds.fan_out]):
                    limits["rows"] = None
    for newer in fresh_reads:
        if any(item not in selected for item, _ in newer.links):
            limits["rows"] = None
        cause = newer.cause or cause
        if newer.outside_window:
            limits["time_window"] = None
    assert set(result.limits) == limits.keys() and result.cause == cause, (result, limits, cause)
