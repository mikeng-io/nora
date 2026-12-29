"""Read the uncapped key-stream size before timing an explicit graph selector."""

from unittest.mock import patch

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory.adapters.query_engine_search import _permitted_room_keys
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS, LEXICAL_SCOPE_ROWS
from tests.fixtures.graph_query_measurements import _statement_count


async def seed_census(engine, cases):
    census, counts = {}, {}
    search = SqlGraphRead._search

    for name, request in cases.items():
        seeds = []

        async def observe(read, operation, query, embedding, model, *, seeds=seeds, **asked):
            scope = read._audience.scope if read._audience is not None else None
            rooms = (None if scope is None or scope.search_rooms is None
                     else _permitted_room_keys(scope))
            with _statement_count(engine) as statements:
                result = await search(read, operation, query, embedding, model, **asked)
            ann = any("ann_vector_candidates" in sql for sql, _ in statements)
            seeds.append((read.unit, operation, model, read._time, rooms, result, ann))
            return result

        try:
            with patch.object(SqlGraphRead, "_search", observe):
                await request()
            error = None
        except AssertionError as exc:
            error = str(exc).split("\n", 1)[0][:180] or "fixture assertion failed"

        rows = []
        async with engine.connect() as conn:
            for unit, operation, model, time, rooms, result, ann in seeds:
                key = (unit, operation, model, time, rooms)
                if key not in counts:
                    s = GRAPH_SEARCH.c
                    source = [s.unit == unit]
                    if model is None:
                        source.append(s.table_name.is_not(None))
                    else:
                        source.extend((s.embedding.is_not(None), s.embedding_model == model))
                    if rooms is not None:
                        source.append(s.lineage_room.in_(rooms))
                    event = sa.func.coalesce(s.occurred_at, s.asserted_at)
                    dates = []
                    if time.seed_window is not None:
                        dates.append(event >= time.seed_window.since)
                    if time.seed_end is not None:
                        dates.append(event <= time.seed_end)
                    raw = await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH)
                                             .where(*source))
                    inside = await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH)
                                                .where(*source, *dates))
                    counts[key] = raw, inside
                raw, inside = counts[key]
                cap = EXACT_VECTOR_SCOPE_ROWS if operation == "vector" else LEXICAL_SCOPE_ROWS
                # Mechanical time bounds constrain the ranked rows after the raw key probe.
                branch_keys = raw if (
                    (rooms is None and time.seed_window is not None)
                    or (operation == "vector" and time.seed_window is None)
                ) else inside
                branch = "exact" if branch_keys <= cap else (
                    "approximate" if operation == "vector" else "sample"
                )
                if result.status == "unavailable":
                    branch = "unavailable"
                elif operation == "vector":
                    assert ann == (branch == "approximate"), (name, branch, ann)
                else:
                    sampled = result.stop is not None and result.stop.bound == "breadth"
                    assert sampled == (branch == "sample"), (name, branch, result.stop)
                rows.append({
                    "operation": operation, "model": model, "status": result.status,
                    "cause": result.cause, "in_window_keys": inside, "raw_keys": raw,
                    "branch_keys": branch_keys, "branch": branch,
                    "floor": time.seed_window.since if time.seed_window else None,
                    "ceiling": time.seed_end, "rooms": len(rooms) if rooms is not None else None,
                    "outside": result.outside_seed_window,
                })
        census[name] = {"seeds": rows, "failed": error}
    return census
