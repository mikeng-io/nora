"""Run the vector seed against independently built indexes for each fixture."""

import json
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict
from inspect import getsource
from itertools import batched
from random import Random
from statistics import median
from time import monotonic, perf_counter
from unittest.mock import patch

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects.postgresql import ARRAY

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import _analyze_graph_query_tables, head_revision
from nora.memory import GraphReadBudget, GraphReadTime, wire
from nora.memory.adapters.query_engine_search import _search_scope
from nora.memory.adapters.query_engine_session import _INACTIVE
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import ReadingRoom, RetrievalBounds
from tests.fixtures.graph_query_legacy import WALL_STABILITY_SAMPLES, legacy_vector_receipt
from tests.fixtures.graph_query_measurements import (
    _examined_rows,
    _executed_plan,
    _nodes,
    _p95,
    _statement_count,
    _visit,
)
from tests.fixtures.graph_query_shapes import (
    _RECALL_WIDTH,
    RECALL_MODEL,
    REVIEW_PROBE_NOW,
    _full_recall_vector,
    _normal,
    cluster_foreground_vectors,
    seed_ann_probe,
    seed_distinguishable_recall,
    seed_request_history,
)
from tests.fixtures.graph_query_templates import (
    persistent_fixture_url,
    populated_template,
)
from tests.infra.test_retrieval_scope import DM, OTHER, OTHER_ROOM, PERSON, READ, UNIT

_VECTOR_INDEX = "idx_graph_search_embedding_256"
_SCOPE_INDEX = "idx_graph_search_vector_room_key"
_VECTOR = [1.0, *([0.0] * 2047)]
_LEGACY_RE_RANK_CANDIDATES = 50
DENSE_RETRIEVAL_BOUNDS = declaration("called").bounds(REVIEW_PROBE_NOW)
_ROOMS = {"main": READ, "small_room": ReadingRoom("signal", OTHER_ROOM),
          "dm": ReadingRoom("signal", DM)}


async def fixture_vector_index_ddl(conn, statement):
    """Keep fixture index builds within the local container's shared memory."""
    await conn.exec_driver_sql("SET LOCAL max_parallel_maintenance_workers = 0")
    await conn.exec_driver_sql(statement)


async def _remove_vector_index(engine):
    async with engine.begin() as conn:
        definition = await conn.exec_driver_sql(
            "SELECT pg_get_indexdef('idx_graph_search_embedding_256'::regclass)"
        )
        create_index = definition.scalar_one()
        await conn.exec_driver_sql("DROP INDEX idx_graph_search_embedding_256")
        return create_index


def _dense_seed_query():
    rng = Random(312_941)
    return _full_recall_vector(_normal([rng.gauss(0, 1) for _ in range(_RECALL_WIDTH)]))


async def _seed_request_vectors(engine, size, after, multiplier, *, dense):
    await seed_request_history(engine, UNIT, size, after=after, multiplier=multiplier, vectors=True)
    if after == 0:
        async with engine.begin() as conn:
            await seed_ann_probe(conn, UNIT, (PERSON, OTHER), diverse=True)
            await cluster_foreground_vectors(conn, UNIT)
            if dense:
                queries = await seed_distinguishable_recall(conn, UNIT)
                assert queries[0] == _dense_seed_query()


_REQUEST_RECIPE = getsource(_seed_request_vectors)


async def request_templates(size, multipliers=(1, 10)):
    if persistent_fixture_url() is None:
        return {}
    templates = {}
    for after, multiplier in ((0, 1), (1, 10)):
        if multiplier not in multipliers:
            continue
        async def populate(url, after=after, multiplier=multiplier):
            engine = create_sql_engine(url)
            try:
                definition = await _remove_vector_index(engine)
                await _seed_request_vectors(engine, size, after, multiplier, dense=True)
                async with engine.begin() as conn:
                    await fixture_vector_index_ddl(conn, definition)
                await _analyze_graph_query_tables(engine, reader_indexes=True)
            finally:
                await engine.dispose()

        templates[multiplier] = await populated_template(
            f"request-{size}-{multiplier}", head_revision(), populate, base=templates.get(1),
            recipe=_REQUEST_RECIPE,
        )
    return templates


@asynccontextmanager
async def request_database(engine, template):
    if template is None:
        yield engine
        return
    async with template.clone() as url:
        cloned = create_sql_engine(url)
        try:
            yield cloned
        finally:
            await cloned.dispose()


async def vector_growth(
    scenario, size, *, builds, record_property, measure_requests=None, templates=None,
):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    results = {}
    scopes = {}
    legacy = {}
    fixtures = {}
    templates = templates or {}
    exact_query = _dense_seed_query() if builds > 1 else None
    for after, multiplier in ((0, 1), (1, 10)):
        template = templates.get(multiplier)
        async with request_database(scenario.engine, template) as db:
            store = wire.graph_query_engine(db, access, lineage)
            retrieval = SqlRetrieval(db, access, lineage, RECALL_MODEL)
            create_index = await _remove_vector_index(db)
            if template is None:
                start = monotonic()
                await _seed_request_vectors(db, size, after, multiplier, dense=True)
                load_seconds = monotonic() - start
            results[multiplier] = [
                await _build_and_measure(db, store, create_index, n, measure_time=builds > 1,
                                         extended=(retrieval, exact_query) if exact_query else None)
                for n in range(builds)
            ]
            if template is None:
                first = results[multiplier][0]["main"]
                async with db.connect() as conn:
                    bytes_ = await conn.scalar(sa.text(
                        "SELECT pg_database_size(current_database())",
                    ))
                preparation_seconds = first["build_seconds"] + first["analyze_seconds"]
                fixtures[multiplier] = {
                    "load_seconds": load_seconds + preparation_seconds,
                    "database_bytes": bytes_,
                }
            else:
                fixtures[multiplier] = template.receipt()
            if measure_requests is not None:
                await measure_requests(db, multiplier)
            if builds > 1:
                scopes[multiplier] = await _measure_room_scopes(store)
                legacy[multiplier] = await legacy_vector_receipt(db)
    ratios = {
        label: {
            key: [second[label][key] / max(1, first[label][key])
                  for first, second in zip(results[1], results[10], strict=True)]
            for key in ("rows", "buffers")
        }
        for label in results[1][0]
    }
    summary = {
        label: {key: (min(data), median(data), max(data)) for key, data in room.items()}
        for label, room in ratios.items()
    }
    legacy_ratios = {
        multiplier: {
            label: [result[label]["p95_ms"] / reading["p95_ms"] for result in results[multiplier]]
            for label, reading in prior.get("rooms", {}).items() if reading["status"] == "completed"
        }
        for multiplier, prior in legacy.items()
    }
    ratio_bounds = {
        multiplier: {
            label: [read[label]["p95_ms"] / lower for read in results[multiplier]]
            for label, reading in prior.get("rooms", {}).items()
            if (lower := reading.get("p95_lower_bound_ms")) is not None
        }
        for multiplier, prior in legacy.items()
    }
    record_property(f"{size}_vector_growth", json.dumps({
        "readings": results, "ratios": ratios, "min_median_max": summary, "scopes": scopes,
        "legacy": legacy, "post_pre_p95_ratios": legacy_ratios,
        "post_pre_p95_upper_bounds": ratio_bounds, "fixtures": fixtures,
    }))
    for builds_at_size in results.values():
        for per_room in builds_at_size:
            for label in _ROOMS:
                _assert_exact_scope(per_room[label])
            if exact_query:
                _assert_extended_exact_scope(per_room["extended_exact_retrieval"])
    gated = (*_ROOMS, "extended_exact_retrieval") if exact_query else tuple(_ROOMS)
    assert all(max(data) <= 1.25 for label in gated for data in ratios[label].values()), summary
    for multiplier, prior in legacy.items():
        assert prior["status"] == "measured", prior
        assert all(room["status"] in {"completed", "censored"}
                   for room in prior["rooms"].values()), prior
        for label, ratios_for_room in legacy_ratios[multiplier].items():
            assert prior["rooms"][label]["completed"] == WALL_STABILITY_SAMPLES, (label, prior)
            assert max(ratios_for_room) <= 1.0, (label, ratios_for_room)
        for label, room in prior["rooms"].items():
            if room["status"] == "censored":
                bounds = ratio_bounds[multiplier][label]
                assert max(bounds) < 1.0, (label, bounds)
    if builds > 1:
        for first, grown in zip(results[1], results[10], strict=True):
            for label in gated:
                first_p95 = first[label]["p95_ms"]
                grown_p95 = grown[label]["p95_ms"]
                assert max(first_p95, grown_p95) <= 200, (label, first_p95, grown_p95)
                assert grown_p95 <= max(1.25 * first_p95, first_p95 + 10), (
                    label, first_p95, grown_p95,
                )


def _assert_exact_scope(read):
    assert read["ids"] == ["fixture-guess:1"], read
    assert read["status"] == "ok", read
    assert _SCOPE_INDEX in read["indexes"], read
    assert _VECTOR_INDEX not in read["indexes"], read
    assert all(scan["type"] != "Seq Scan" for scan in read["plans"]), read
    assert read["temp_read"] == read["temp_written"] == 0, read


def _assert_extended_exact_scope(read):
    assert read["ids"] and read["ids"][0] == "fixture-guess:701", read
    assert read["status"] == "ok" and read["cause"] is None, read
    assert _SCOPE_INDEX in read["indexes"] and _VECTOR_INDEX not in read["indexes"], read
    assert all(scan["type"] != "Seq Scan" for scan in read["plans"]), read
    assert read["temp_read"] == read["temp_written"] == 0, read


async def _measure_room_scopes(store):
    """Count both SQL candidate eligibility and full admission on held keys."""
    time = GraphReadTime(REVIEW_PROBE_NOW)
    budget = GraphReadBudget(500, 500, 4, 500, 500, 120)
    table = GRAPH_SEARCH.c
    scope_results = {}
    for label, room in _ROOMS.items():
        async with store.open_audience(room, frozenset(), time, budget) as read:
            has_vector = (table.embedding_model == "fixture-model") & table.embedding.is_not(None)
            population = (await read._conn.execute(sa.select(
                table.graph_id, has_vector.label("embedded"),
            ).where(table.unit == UNIT))).all()
            prefilter = _search_scope(UNIT, time, read._audience.scope)
            sql_counts = (await read._conn.execute(sa.select(
                sa.func.count(), sa.func.count().filter(table.embedding_model == "fixture-model",
                                                        table.embedding.is_not(None)),
            ).select_from(GRAPH_SEARCH).where(*prefilter))).one()
            embedded = {r.graph_id for r in population if r.embedded}
            admitted = admitted_vectors = 0
            for batch in batched((row.graph_id for row in population), 500):
                result = await read.open_rows(batch, projection="structure")
                assert result.status == "ok", result.cause
                live = {r.graph_id for r in result.values
                        if r.state not in _INACTIVE and not r.deleted_source}
                admitted += len(live)
                admitted_vectors += len(live & embedded)
        scope_results[label] = {
            "unit_searchable": len(population), "unit_embedded": len(embedded),
            "sql_searchable": sql_counts[0], "sql_embedded": sql_counts[1],
            "admitted_searchable": admitted, "admitted_embedded": admitted_vectors,
        }
    return scope_results


async def _build_and_measure(engine, store, create_index, prior_builds, *, measure_time, extended):
    started = monotonic()
    # This database belongs to the fixture. Rebuild only the measured index,
    # holding the heap, row population and every other index fixed.
    async with engine.begin() as conn:
        await fixture_vector_index_ddl(
            conn, "REINDEX INDEX idx_graph_search_embedding_256" if prior_builds else create_index,
        )
    build_seconds = monotonic() - started
    started = monotonic()
    await _analyze_graph_query_tables(engine, reader_indexes=True)
    analyze_seconds = monotonic() - started
    p95s = dict.fromkeys(_ROOMS)
    if measure_time:
        timings = {label: _time_vector(store, room) for label, room in _ROOMS.items()}
        if extended:
            retrieval, query = extended
            timings["extended_exact_retrieval"] = lambda: time_retrieval_vector(retrieval, query)
            timings["extended_exact_reference_50"] = _time_vector(
                store, READ, vector=query, model=RECALL_MODEL,
                candidates=_LEGACY_RE_RANK_CANDIDATES,
            )
        consumers = frozenset(timings.keys() - {"extended_exact_reference_50"})
        p95s = await _p95(timings, more_samples=consumers)
    readings = {
        label: {**await measure_vector(engine, store, room), "p95_ms": p95s[label],
                "build_seconds": build_seconds, "analyze_seconds": analyze_seconds}
        for label, room in _ROOMS.items()
    }
    if extended:
        retrieval, query = extended
        readings["extended_exact_retrieval"] = {
            **await measure_retrieval_vector(engine, retrieval, query),
            "p95_ms": p95s["extended_exact_retrieval"],
        }
        readings["extended_exact_reference_50"] = {**await measure_vector(
            engine, store, vector=query, compare=False, model=RECALL_MODEL,
            candidates=_LEGACY_RE_RANK_CANDIDATES,
        ), "p95_ms": p95s["extended_exact_reference_50"]}
    return readings


def _time_vector(store, room, *, vector=_VECTOR, model="fixture-model", candidates=12):
    budget = GraphReadBudget(20, candidates, 4, 20, 1, 10)

    async def vector_seed():
        async with store.open_audience(
            room, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
        ) as read:
            result = await read.vector(vector, model)
        assert result.status in {"ok", "partial"}, result.cause

    return vector_seed


async def time_retrieval_vector(
    retrieval, vector, bounds: RetrievalBounds = DENSE_RETRIEVAL_BOUNDS,
):
    async with retrieval.open_retrieval(
        READ, frozenset(), None, bounds, REVIEW_PROBE_NOW,
    ) as graph:
        return await graph.vector(vector)


async def measure_vector(engine, store, room=READ, *, vector=_VECTOR, slots=1, compare=True,
                         candidates=12, model="fixture-model"):
    budget = GraphReadBudget(20, candidates, 4, 20, slots, 10)
    started = perf_counter()
    async with store.open_audience(
        room, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
    ) as read:
        with _statement_count(engine) as statements:
            result = await read.vector(vector, model)
        elapsed_ms = (perf_counter() - started) * 1000
        plan = await _measure_vector_plan(read, statements)
        ranked = plan["ranked_ids"]
        admitted = await read._read_structure(ranked)
        compared = (
            await compare_vectors(read, tuple(row.graph_id for row in result.values))
            if compare else []
        )
    return {
        "status": result.status, "ids": [row.graph_id for row in result.values],
        "cause": result.cause, "stop": asdict(result.stop) if result.stop else None,
        "ranked_admitted": len(admitted), "elapsed_ms": elapsed_ms,
        "compared": compared, **plan,
    }


async def measure_retrieval_vector(
    engine, retrieval, vector, bounds: RetrievalBounds = DENSE_RETRIEVAL_BOUNDS,
):
    async with retrieval.open_retrieval(
        READ, frozenset(), None, bounds, REVIEW_PROBE_NOW,
    ) as graph:
        vector_read = graph._read.vector
        observed = []

        async def record(*args, **kwargs):
            result = await vector_read(*args, **kwargs)
            observed.append(result)
            return result

        with (
            patch.object(graph._read, "vector", side_effect=record),
            _statement_count(engine) as statements,
        ):
            result = await graph.vector(vector)
        read_status, = observed
        return {"ids": result.ids, "cause": result.cause, "outside": result.outside_window,
                "status": read_status.status,
                **await _measure_vector_plan(graph._read, statements)}


async def _measure_vector_plan(read, statements):
    planned = [(sql, args, await _executed_plan(read._conn, sql, args))
               for sql, args in statements if "FROM graph_search" in sql]
    plans = [plan for _, _, plan in planned]
    ann = next((entry for entry in planned if "subvector(" in entry[0]), None)
    ranking = ann or next((entry for entry in planned
                           if "vector_scope_sample AS MATERIALIZED" in entry[0]), None)
    ranked = ()
    if ranking is not None:
        sql, args, _ = ranking
        ids = await read._conn.exec_driver_sql(sql, args)
        ranked = tuple(ids.scalars())[:read._budget.candidates]
    nodes = [node for plan in plans for node in _nodes(plan)]
    phases = {
        "CTE vector_scope_count": "scope_count",
        "CTE vector_scope_sample": "exact_scoring",
        "CTE exact_vector_ranks": "exact_scoring",
    }
    scan_phase = {id(scan): phases[node["Subplan Name"]]
                  for node in nodes if node.get("Subplan Name") in phases
                  for scan in _nodes(node) if scan.get("Relation Name") == "graph_search"}
    scans = [{"type": node["Node Type"], "index": node.get("Index Name"),
              "phase": scan_phase.get(id(node), "search"), "loops": node["Actual Loops"],
              "estimated": node["Plan Rows"], "rows": _visit(node),
              "rows_after_filter": node["Actual Rows"] * node["Actual Loops"],
              "heap_fetches": node.get("Heap Fetches", 0),
              "filtered_rows": node.get("Rows Removed by Filter", 0) * node["Actual Loops"],
              "order": (node.get("Order By") or "").split(" <=> ")[0],
              "filter": node.get("Filter"), "cost": node["Total Cost"]}
             for node in nodes if node.get("Relation Name") == "graph_search"]
    visits = sum(_examined_rows(plan) for plan in plans)
    buffer_kinds = {key: sum(plan.get(key, 0) for plan in plans) for key in (
        "Shared Hit Blocks", "Shared Read Blocks", "Local Hit Blocks", "Local Read Blocks",
    )}
    return {
        "ranked": len(ranked), "ranked_ids": ranked,
        "requested_rows": read._budget.rows, "candidate_budget": read._budget.candidates,
        "plans": scans, "indexes": [n["Index Name"] for n in nodes if "Index Name" in n],
        "index_conditions": [(n["Index Name"], n["Plan Rows"], n.get("Index Cond"))
                             for n in nodes if "Index Name" in n],
        "rows": visits, "buffers": sum(buffer_kinds.values()),
        "ann_buffers": sum(ann[2].get(key, 0) for key in buffer_kinds) if ann else 0,
        "scope_probe_buffers": sum(
            plan.get(key, 0) for sql, _, plan in planned if "vector_scope_count" in sql
            for key in buffer_kinds
        ),
        "buffer_kinds": buffer_kinds,
        "join_filter_rows": sum(node.get("Rows Removed by Join Filter", 0) * node["Actual Loops"]
                                for node in nodes),
        "temp_read": sum(plan.get("Temp Read Blocks", 0) for plan in plans),
        "temp_written": sum(plan.get("Temp Written Blocks", 0) for plan in plans),
    }


async def exact_vector_rankings(store, vectors, model="fixture-model"):
    budget = GraphReadBudget(500, 500, 4, 500, 500, 120)
    time = GraphReadTime(REVIEW_PROBE_NOW)
    async with store.open_audience(READ, frozenset(), time, budget) as read:
        search = GRAPH_SEARCH.c
        keys = tuple(await read._conn.scalars(sa.select(search.graph_id).where(
            search.unit == UNIT, search.embedding_model == model,
            search.embedding.is_not(None),
        )))
        admitted = []
        for batch in batched(keys, budget.rows):
            structure = await read._read_structure(batch)
            admitted.extend(
                key for key, (route, image, removed) in structure.items()
                if not removed and not route.tombstoned and image.get("state") not in _INACTIVE
            )
        leading = sa.cast(sa.func.subvector(search.embedding, 1, 256), HALFVEC(256))
        eligible = sa.bindparam("oracle_ids", admitted, type_=ARRAY(sa.Text))
        rankings = []
        for vector in vectors:
            prefix_query = sa.cast(
                sa.bindparam(None, vector[:256], type_=HALFVEC(256)), HALFVEC(256),
            )
            index_distance = sa.func.l2_normalize(leading).op("<#>")(
                sa.func.l2_normalize(prefix_query),
            )
            # No nearest-neighbour ORDER BY or LIMIT is sent to SQL for the oracle.
            scores = (await read._conn.execute(sa.select(
                search.graph_id, search.embedding.cosine_distance(vector).label("full"),
                leading.cosine_distance(vector[:256]).label("prefix"),
                index_distance.label("index_distance"),
            ).where(search.unit == UNIT, search.graph_id == sa.any_(eligible)))).all()
            full = sorted(scores, key=lambda row: (row.full, row.graph_id))
            prefix = sorted(scores, key=lambda row: (row.prefix, row.graph_id))
            prefix_ranks = {row.graph_id: rank for rank, row in enumerate(prefix, 1)}
            index_ranks = _index_tied_ranks(scores)
            rankings.append({row.graph_id: {"full_rank": rank, "full_distance": row.full,
                                            "prefix_rank": prefix_ranks[row.graph_id],
                                            "prefix_distance": row.prefix,
                                            "index_distance": row.index_distance,
                                            "index_rank_range": index_ranks[row.index_distance]}
                             for rank, row in enumerate(full, 1)})
    return rankings


def _index_tied_ranks(scores):
    counts = Counter(row.index_distance for row in scores)
    ranges = {}
    next_rank = 1
    for distance, count in sorted(counts.items()):
        ranges[distance] = (next_rank, next_rank + count - 1)
        next_rank += count
    return ranges


async def compare_vectors(read, returned: tuple[str, ...]):
    key = "fixture-guess:1"
    ids = tuple(dict.fromkeys((key, *returned)))
    structure = await read._read_structure(ids)
    admitted = {
        graph_id for graph_id, (route, image, removed) in structure.items()
        if not removed and not route.tombstoned and image.get("state") not in _INACTIVE
    }
    search = GRAPH_SEARCH.c
    allowed = sa.and_(*_search_scope(UNIT, read._time, read._audience.scope),
                      search.embedding_model == "fixture-model", search.embedding.is_not(None))
    leading = sa.cast(sa.func.subvector(search.embedding, 1, 256), HALFVEC(256))
    compared = (await read._conn.execute(sa.select(
        search.graph_id, search.table_name, search.origin_room, search.lineage,
        search.embedding.cosine_distance(_VECTOR).label("distance"),
        leading.cosine_distance(_VECTOR[:256]).label("leading_distance"),
        allowed.label("sql_eligible"),
    ).where(search.unit == UNIT, search.graph_id.in_(ids)))).mappings().all()
    return [dict(row, admitted=row["graph_id"] in admitted, expected=row["graph_id"] == key)
            for row in compared]
