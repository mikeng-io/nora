"""Explicit measurements of graph read wall time and work at scale."""

import gc
import json
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from math import ceil, sqrt
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.migrations_runner import _analyze_graph_query_tables, head_revision
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.adapters import query_engine_edges, query_engine_rows, query_engine_session
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.memory.wire import graph_query_engine
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.fixtures.graph_query_axis1 import axis1_requests_from_template
from tests.fixtures.graph_query_cases import (
    request_cases,
    request_cases_from_template,
    request_foreground_templates,
)
from tests.fixtures.graph_query_growth_pair import request_growth_templates
from tests.fixtures.graph_query_legacy import (
    REQUEST_CEILINGS_MS,
    REQUEST_STABILITY_PATHS,
    WALL_STABILITY_SAMPLES,
    legacy_request_receipt,
)
from tests.fixtures.graph_query_measurements import (
    _assert_portable_lexical,
    _assert_portable_plan,
    _assert_request_work_growth,
    _p95,
    _portable_page_comparison,
    _request_growth_receipt,
    _request_work,
)
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_shapes import (
    COMMON_REVIEW_TERM,
    DENSE_FIXTURE_ROWS,
    PROBE_NEARER,
    RECALL_MODEL,
    REQUEST_SHAPES,
    REVIEW_PROBE_NOW,
    cluster_foreground_vectors,
    grow_distinguishable_recall_scope,
    seed_ann_probe,
    seed_distinguishable_recall,
    seed_request_history,
    seed_review_probe,
)
from tests.fixtures.graph_query_templates import populated_template
from tests.fixtures.graph_query_vector_probe import (
    DENSE_RETRIEVAL_BOUNDS,
    _time_vector,
    exact_vector_rankings,
    fixture_vector_index_ddl,
    measure_retrieval_vector,
    measure_vector,
    request_database,
    request_templates,
    time_retrieval_vector,
    vector_growth,
)
from tests.infra import test_called_pass_context as called_path
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import (
    READ,
    UNIT,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario

pytestmark = [pytest.mark.usefixtures("graph_query_provenance"), pytest.mark.own_postgres]


async def test_graph_query_templates_reuse_matching_data_and_isolate_clones(pg_url, monkeypatch):
    url = make_url(pg_url).set(database="nora_graph_query_fixtures")
    admin = create_async_engine(pg_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.exec_driver_sql("CREATE DATABASE nora_graph_query_fixtures")
        monkeypatch.setenv(
            "NORA_GRAPH_QUERY_TEMPLATE_URL", url.render_as_string(hide_password=False),
        )
        seeds = []

        async def populate(target):
            seeds.append(len(seeds) + 1)
            engine = create_async_engine(target)
            try:
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("CREATE TABLE fixture_probe (value int NOT NULL)")
                    await conn.execute(sa.text("INSERT INTO fixture_probe VALUES (:value)"),
                                       {"value": seeds[-1]})
            finally:
                await engine.dispose()

        template = await populated_template("probe", head_revision(), populate, recipe="first")
        same = await populated_template("probe", head_revision(), populate, recipe="first")
        assert template == same and seeds == [1]
        for expected, value in ((1, 99), (1, 77)):
            async with same.clone() as cloned:
                engine = create_async_engine(cloned)
                try:
                    async with engine.begin() as conn:
                        readback = await conn.scalar(sa.text("SELECT value FROM fixture_probe"))
                        assert readback == expected
                        await conn.execute(sa.text("UPDATE fixture_probe SET value = :value"),
                                           {"value": value})
                finally:
                    await engine.dispose()
        changed = await populated_template("probe", head_revision(), populate, recipe="second")
        assert seeds == [1, 2] and changed.digest != template.digest
        async with admin.connect() as conn:
            assert not await conn.scalar(sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :old)",
            ), {"old": template.name})
    finally:
        await admin.dispose()


async def test_common_term_search_p95(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(12, 12, 4, 12, 12, 12)
    await scenario.exchange("talk", COMMON_REVIEW_TERM)

    async def common_term():
        async with engine.open_audience(
            READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
        ) as read:
            result = await read.lexical(COMMON_REVIEW_TERM)
        assert result.status == "ok"
        assert len(result.values) == 12

    timings = {}
    for first, last in ((1, 300), (301, 3000)):
        unit = UNIT if first == 1 else "other-lexical-unit"
        async with scenario.engine.begin() as conn:
            await seed_review_probe(conn, unit, first, last)
        timings[last] = (await _p95({"common_term": common_term}))["common_term"]
    record_property("common_term_p95_ms", json.dumps(timings))
    assert all(p95 <= 500 for p95 in timings.values()), timings
    first, bigger = timings[300], timings[3000]
    assert bigger <= max(1.25 * first, first + 10), timings


def _oracle_recall(oracle, plan):
    expected = next(iter(oracle))
    top_full = set(list(oracle)[:10])
    top_prefix = {key for key, scores in oracle.items() if scores["prefix_rank"] <= 10}
    ranked = set(plan["ranked_ids"])
    returned = plan["ids"][:10]
    return {
        "oracle": {"id": expected, **oracle[expected]},
        "returned": [{"id": key, **oracle[key]} for key in returned],
        "prefix_full_top_10_overlap": len(top_prefix & top_full),
        "index_prefix_hits": len(top_prefix & ranked),
        "index_contains_oracle": expected in ranked,
        "top_1_agrees": bool(returned and returned[0] == expected),
        "top_k_agrees": len(top_full.intersection(returned)),
    }


async def test_distinguishable_dense_recall_at_retrieval_budget(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage)
    retrieval = SqlRetrieval(scenario.engine, access, lineage, RECALL_MODEL)
    async with scenario.engine.begin() as conn:
        definition = await _remove_vector_index(conn)
        queries = await seed_distinguishable_recall(conn, UNIT)
        await grow_distinguishable_recall_scope(conn, UNIT, DENSE_FIXTURE_ROWS)
        await fixture_vector_index_ddl(conn, definition)
    await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
    await _dense_window_size(scenario.engine, RECALL_MODEL, DENSE_FIXTURE_ROWS, record_property)
    oracles = await exact_vector_rankings(engine, queries, RECALL_MODEL)
    for oracle in oracles:
        assert len(oracle) == DENSE_FIXTURE_ROWS
        assert all(start == end for start, end in (
            data["index_rank_range"] for data in list(oracle.values())[:10]
        )), list(oracle.items())[:10]

    samples = []
    for build in range(5):
        if build:
            async with scenario.engine.begin() as conn:
                await fixture_vector_index_ddl(conn, "REINDEX INDEX idx_graph_search_embedding_256")
        samples.append({"build": build, **await _measure_real_recall_set(
            scenario.engine, engine, retrieval, queries, oracles,
        )})
    record_property("distinguishable_dense_recall", json.dumps(samples))
    for sample in samples:
        for occasion in ("called", "wake"):
            reading = sample[occasion]
            assert reading["top_1_hits"] >= 27, (sample["build"], occasion, reading)
            assert reading["top_10_hits"] >= 285, (sample["build"], occasion, reading)
            assert reading["p95_ms"] <= 200, (sample["build"], occasion, reading["p95_ms"])
            for read in reading["reads"]:
                assert "idx_graph_search_embedding_256" in read["indexes"], read
                assert read["temp_read"] == read["temp_written"] == 0, read

    # Read through the same service used by call and wake assembly as well.
    query = "unmatched synthetic vector probe question K8K4F7"
    service = RetrievalService(retrieval, FakeQueryEmbedder({query: queries[0]}))
    shown = await service.retrieve(
        READ, RetrievalAnchors(query=query), DENSE_RETRIEVAL_BOUNDS, now=REVIEW_PROBE_NOW,
    )
    assert shown.status in {"ok", "partial"}, shown.cause
    assert tuple(row.graph_id for row in shown.rows[:10]) == (
        samples[-1]["called"]["reads"][0]["ids"][:10]
    )


async def _remove_vector_index(conn):
    definition = await conn.scalar(sa.text(
        "SELECT pg_get_indexdef('idx_graph_search_embedding_256'::regclass)"
    ))
    await conn.exec_driver_sql("DROP INDEX idx_graph_search_embedding_256")
    return definition


async def _dense_window_size(engine, model, expected, record_property):
    counts = {}
    s = GRAPH_SEARCH.c
    event = sa.func.coalesce(s.occurred_at, s.asserted_at)
    async with engine.connect() as conn:
        for occasion in ("called", "wake"):
            window = declaration(occasion).bounds(REVIEW_PROBE_NOW)
            counts[occasion] = await conn.scalar(sa.select(sa.func.count()).where(
                s.unit == UNIT, s.embedding_model == model, s.embedding.is_not(None),
                s.lineage_room == "", event.between(window.since, window.until),
            ))
    record_property(f"dense_scope_{expected}_preflight", json.dumps(counts))
    assert counts == {"called": expected, "wake": expected} and expected > EXACT_VECTOR_SCOPE_ROWS


async def _measure_real_recall_set(db, engine, retrieval, queries, oracles):
    actual = {"called": (DENSE_RETRIEVAL_BOUNDS, 128),
              "wake": (declaration("wake").bounds(REVIEW_PROBE_NOW), 160)}
    elapsed = {occasion: await _time_recall_set(retrieval, queries, bounds)
               for occasion, (bounds, _) in actual.items()}
    reports = {"called": [], "wake": [], "50": [], "12": []}
    for vector, oracle in zip(queries, oracles, strict=True):
        for occasion, (bounds, budget) in actual.items():
            measured = await measure_retrieval_vector(
                db, retrieval, vector, bounds, compare_confirmation=True,
            )
            assert measured["candidate_budget"] == budget
            reports[occasion].append(_recall_receipt(oracle, measured))
        for candidates in (50, 12):
            reference = await measure_vector(db, engine, vector=vector, slots=10, compare=False,
                                             model=RECALL_MODEL, candidates=candidates)
            reports[str(candidates)].append(_recall_receipt(oracle, reference))
    summaries = {name: _summarize_recall(reads) for name, reads in reports.items()}
    for occasion in actual:
        summaries[occasion]["p95_ms"] = _nearest_p95(elapsed[occasion])
    return summaries


async def _time_recall_set(retrieval, queries, bounds):
    for vector in queries[:5]:
        await time_retrieval_vector(retrieval, vector, bounds)
    elapsed = []
    for vector in queries:
        started = perf_counter()
        result = await time_retrieval_vector(retrieval, vector, bounds)
        elapsed.append(1000 * (perf_counter() - started))
        assert result.ids and "time_window" not in result.reasons, result
    return elapsed


def _nearest_p95(values):
    return sorted(values)[ceil(0.95 * len(values)) - 1]


async def test_called_reply_route_cache_collection_diagnostic(scenario, record_property):
    pair = await request_growth_templates(scenario, "small", real_unit_growth=True)
    if not pair:
        pytest.skip("the small growth pair requires NORA_GRAPH_QUERY_TEMPLATE_URL")
    factory = query_engine_rows.live_route_statement
    modules = (query_engine_rows, query_engine_session, query_engine_edges)
    results = {}
    for scale, template in pair.items():
        async with request_database(scenario.engine, template) as db:
            _, paths = await axis1_requests_from_template(
                replace(scenario, engine=db), template.foreground,
            )
            modes = ("uncached", "cached") if scale == 1 else ("cached", "uncached")
            reports = {}
            for mode in modes:
                with ExitStack() as active:
                    if mode == "uncached":
                        for module in modules:
                            active.enter_context(patch.object(
                                module, "live_route_statement", factory.__wrapped__,
                            ))
                    reports[mode] = await _called_collection_samples(paths["called"])
            results[scale] = reports
    record_property("called_reply_route_cache_collection_diagnostic", json.dumps({
        "measurements": results,
        "fixtures": {scale: template.receipt() for scale, template in pair.items()},
    }))


async def _called_collection_samples(request):
    for _ in range(5):
        await request()
    collections = 0

    def collection(phase, info):
        nonlocal collections
        if phase == "start" and info["generation"] == 2:
            collections += 1

    elapsed, events = [], []
    gc.callbacks.append(collection)
    try:
        for _ in range(1_000):
            before = collections
            started = perf_counter()
            await request()
            elapsed.append(1000 * (perf_counter() - started))
            events.append(collections - before)
    finally:
        gc.callbacks.remove(collection)
    middle = median(elapsed)
    tail = [wall > middle + 60 for wall in elapsed]
    n, count = len(tail), sum(tail)
    activity = tuple(zip(tail, events, strict=True))
    return {
        "p50_ms": middle, "p95_ms": _nearest_p95(elapsed), "max_ms": max(elapsed),
        "samples": n, "tail_samples": count, "tail_rate": count / n,
        "tail_with_collection": sum(slow and bool(full) for slow, full in activity),
        "collections_without_tail": sum(full for slow, full in activity if not slow),
        "tail_rate_interval_95": _wilson_interval(count, n),
        "elapsed_ms": elapsed, "full_collections": events,
    }


def _wilson_interval(count, samples):
    rate, z = count / samples, 1.959963984540054
    denominator = 1 + z**2 / samples
    center = (rate + z**2 / (2 * samples)) / denominator
    margin = z * sqrt((rate * (1 - rate) + z**2 / (4 * samples)) / samples) / denominator
    return max(0, center - margin), min(1, center + margin)


def _recall_receipt(oracle, read):
    keys = ("ids", "cause", "rows", "buffers", "ann_buffers", "candidate_budget", "indexes",
            "plans", "temp_read", "temp_written")
    return {**_oracle_recall(oracle, read), **{key: read[key] for key in keys},
            "elapsed_ms": read.get("elapsed_ms")}


def _summarize_recall(reads):
    buffers = [read["buffers"] for read in reads]
    times = [read["elapsed_ms"] for read in reads if read["elapsed_ms"] is not None]
    return {
        "queries": len(reads),
        "top_1_hits": sum(read["top_1_agrees"] for read in reads),
        "top_10_hits": sum(read["top_k_agrees"] for read in reads),
        "buffers_min_median_max": [min(buffers), median(buffers), max(buffers)],
        "p95_ms": _nearest_p95(times) if times else None,
        "reads": reads,
    }


async def test_dense_half_precision_tie_uses_the_best_examined_candidate(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage)
    retrieval = SqlRetrieval(scenario.engine, access, lineage, "fixture-model")
    vector = [1.0, *([0.0] * 2047)]
    async with scenario.engine.begin() as conn:
        await seed_ann_probe(conn, UNIT, total=DENSE_FIXTURE_ROWS, embeddings=False)
    # The search index exists before the claims. Commit each batch of embeddings
    # as the worker does, so the first build measures growth without a reindex.
    for first in range(1, DENSE_FIXTURE_ROWS + 1, 500):
        async with scenario.engine.begin() as conn:
            await cluster_foreground_vectors(
                conn, UNIT, total=min(first + 499, DENSE_FIXTURE_ROWS), wide_tie=True, first=first,
            )
    # The probe's nearer neighbours are bound to a room outside the unit-wide window.
    await _dense_window_size(
        scenario.engine, "fixture-model", DENSE_FIXTURE_ROWS - PROBE_NEARER, record_property,
    )
    before_analyze = {"storage": await _vector_storage(scenario.engine), "plans": {
        occasion: await measure_retrieval_vector(
            scenario.engine, retrieval, vector, declaration(occasion).bounds(REVIEW_PROBE_NOW),
        ) for occasion in ("called", "wake")
    }}
    record_property("dense_tie_before_analyze", json.dumps(before_analyze, default=str))
    await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
    [oracle] = await exact_vector_rankings(engine, [vector])
    reads = []
    plans = []
    storage = {}
    for build in range(5):
        if build:
            async with scenario.engine.begin() as conn:
                await fixture_vector_index_ddl(conn, "REINDEX INDEX idx_graph_search_embedding_256")
        storage[build] = await _vector_storage(scenario.engine)
        called = await measure_retrieval_vector(
            scenario.engine, retrieval, vector, compare_confirmation=True,
        )
        wake = await measure_retrieval_vector(
            scenario.engine, retrieval, vector, declaration("wake").bounds(REVIEW_PROBE_NOW),
            compare_confirmation=True,
        )
        probes = [await measure_vector(scenario.engine, engine, candidates=candidates)
                  for candidates in (50, 12)]
        for read in (called, wake, *probes):
            sample = _recall_receipt(oracle, read)
            reads.append({"build": build, **sample})
            plans.append(read)
    record_property("dense_half_precision_ties", json.dumps(reads))
    record_property("dense_tie_storage", json.dumps(storage, default=str))
    for sample, read in zip(reads, plans, strict=True):
        target = sample["oracle"]
        assert target["index_rank_range"][1] > read["candidate_budget"], target
        assert "idx_graph_search_embedding_256" in read["indexes"], read
        assert read["status"] == "ok", read
        expected = {128: 41, 160: 81, 50: 1, 12: 1}
        assert len(read["ids"]) == expected[read["candidate_budget"]] and read["cause"] is None
        best = min(read["ranked_ids"], key=lambda key: oracle[key]["full_rank"])
        assert read["ids"][0] == best
        assert oracle[best]["index_rank_range"][0] == 1
        assert oracle[best]["full_distance"] - target["full_distance"] <= 2 ** -11


async def _vector_storage(engine):
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text("""
            SELECT c.relname, c.reltuples, c.relpages, pg_relation_size(c.oid) AS bytes,
                   s.n_live_tup, s.n_dead_tup, s.last_analyze, s.last_autoanalyze,
                   s.last_vacuum, s.last_autovacuum
              FROM pg_class c LEFT JOIN pg_stat_user_tables s ON c.oid = s.relid
             WHERE c.oid IN ('graph_search'::regclass,
                             'idx_graph_search_embedding_256'::regclass)
            ORDER BY c.relname
        """))
        return [dict(row) for row in rows.mappings()]


async def test_approximate_vector_cost_does_not_follow_scope_size(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = graph_query_engine(scenario.engine, access, lineage)
    retrieval = SqlRetrieval(scenario.engine, access, lineage, RECALL_MODEL)
    measured, oracles, vacuum_seconds = {}, {}, {}
    for size in (DENSE_FIXTURE_ROWS, 10 * DENSE_FIXTURE_ROWS):
        async with scenario.engine.begin() as conn:
            definition = await _remove_vector_index(conn)
            if size == DENSE_FIXTURE_ROWS:
                vector, *_ = await seed_distinguishable_recall(conn, UNIT)
                await grow_distinguishable_recall_scope(conn, UNIT, size)
        if size > DENSE_FIXTURE_ROWS:
            # The claim writer holds per-claim revocation locks until commit.
            # Load the larger synthetic cohort in transactions of bounded size.
            for after in range(DENSE_FIXTURE_ROWS, size, 5_000):
                async with scenario.engine.begin() as conn:
                    await grow_distinguishable_recall_scope(
                        conn, UNIT, min(after + 5_000, size), after=after,
                    )
        async with scenario.engine.begin() as conn:
            await fixture_vector_index_ddl(conn, definition)
        await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
        started = perf_counter()
        async with scenario.engine.connect() as conn:
            maintenance = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await maintenance.exec_driver_sql("VACUUM (ANALYZE, TRUNCATE FALSE) graph_search")
        vacuum_seconds[size] = perf_counter() - started
        [oracle] = await exact_vector_rankings(store, [vector], RECALL_MODEL)
        assert len(oracle) == size
        await _dense_window_size(scenario.engine, RECALL_MODEL, size, record_property)
        oracles[size] = next(iter(oracle))
        reads = []
        for build in range(5):
            if build:
                async with scenario.engine.begin() as conn:
                    await fixture_vector_index_ddl(
                        conn, "REINDEX INDEX idx_graph_search_embedding_256",
                    )
            occasions = {name: declaration(name).bounds(REVIEW_PROBE_NOW)
                         for name in ("called", "wake")}
            timings = await _p95({
                name: partial(time_retrieval_vector, retrieval, vector, bounds)
                for name, bounds in occasions.items()
            })
            reads.append({name: {**await measure_retrieval_vector(
                scenario.engine, retrieval, vector, bounds,
            ), "p95_ms": timings[name]} for name, bounds in occasions.items()})
        measured[size] = reads
    record_property("dense_scope_growth", json.dumps({
        "plans": measured, "oracles": oracles, "vacuum_seconds": vacuum_seconds,
    }))
    assert len(set(oracles.values())) == 1, oracles
    for first, grown in zip(*measured.values(), strict=True):
        for occasion in first:
            before, after = first[occasion], grown[occasion]
            for read in (before, after):
                assert read["ids"] and read["cause"] is None, read
                assert "idx_graph_search_embedding_256" in read["indexes"], read
                assert all(scan["type"] != "Seq Scan" or not scan["loops"]
                           for scan in read["plans"]), read
                assert all(scan["loops"] == scan["rows"] == 0 for scan in read["plans"]
                           if scan["phase"] == "exact_scoring"), read
                assert read["temp_read"] == read["temp_written"] == 0, read
                [probe] = [scan for scan in read["plans"]
                           if scan["index"] == "idx_graph_search_vector_room_time"
                           and scan["rows_after_filter"]]
                assert probe["type"] == "Index Only Scan" and probe["heap_fetches"] == 0, probe
                assert probe["rows"] == EXACT_VECTOR_SCOPE_ROWS + 1, probe
            assert after["rows"] <= 1.25 * before["rows"], (occasion, before, after)
            assert after["buffers"] <= 1.25 * before["buffers"], (occasion, before, after)
            assert after["scope_probe_buffers"] <= 1.25 * before["scope_probe_buffers"], (
                occasion, before, after,
            )
            assert max(before["p95_ms"], after["p95_ms"]) <= 200, (occasion, before, after)
            assert after["p95_ms"] <= max(1.25 * before["p95_ms"], before["p95_ms"] + 10), (
                occasion, before, after,
            )


async def test_sparse_above_budget_vector_at_tenfold_history(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = graph_query_engine(scenario.engine, access, lineage)
    async with scenario.engine.begin() as conn:
        definition = await _remove_vector_index(conn)
    await seed_request_history(scenario.engine, UNIT, "small", multiplier=10, vectors=True)
    async with scenario.engine.begin() as conn:
        await seed_ann_probe(conn, UNIT, total=DENSE_FIXTURE_ROWS, diverse=True)
        await fixture_vector_index_ddl(conn, definition)
    await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
    read = await measure_vector(
        scenario.engine, store, candidates=128, compare_confirmation=True,
    )
    timings = await _p95({"sparse": _time_vector(store, READ, candidates=128)})
    record_property("sparse_above_budget_vector", json.dumps({**read, "p95_ms": timings["sparse"]}))
    assert timings["sparse"] <= 500, timings
    assert "idx_graph_search_embedding_256" in read["indexes"], read
    assert read["temp_read"] == read["temp_written"] == 0, read
    if read["ids"] != ["fixture-guess:1"]:
        assert read["status"] == "partial", read
        assert read["stop"] == {"operation": "vector", "bound": "candidates"}, read


async def test_small_scoped_vector_seed_ignores_unrelated_rooms(scenario, record_property):
    templates = await request_growth_templates(scenario, "small")
    cases = None
    readings = {}

    async def measure_requests(db, multiplier):
        nonlocal cases
        if templates:
            foreground = templates[multiplier].foreground
            assert foreground is not None
            _, cases = await request_cases_from_template(replace(scenario, engine=db), foreground)
        elif cases is None:
            setup = await called_path.build_called_context(scenario, clock=NOW)
            cases = await request_cases(scenario, setup, vector_seeded=True)
            await _analyze_graph_query_tables(db, reader_indexes=True)
        readings[multiplier] = await _request_work(db, cases)

    await vector_growth(
        scenario, "small", builds=1, record_property=record_property,
        measure_requests=measure_requests, templates=templates,
    )
    growth = _request_growth_receipt(readings[1], readings[10])
    record_property("small_request_work", json.dumps(readings))
    for name, comparison in growth.items():
        first, grown = (readings[scale][name]["plans"] for scale in (1, 10))
        accesses = (
            {"executed_access": [scan for plan in plans for scan in plan["executed_access"]]}
            for plans in (first, grown)
        )
        comparison["page_comparison"] = _portable_page_comparison(*accesses)
    record_property("small_request_growth", json.dumps(growth, sort_keys=True))
    for name, comparison in growth.items():
        assert comparison["rows_margin"] >= 0, (name, "rows", comparison)
        for plan in readings[10][name]["plans"]:
            _assert_portable_plan(plan)
            if "lexical_streams" in plan:
                _assert_portable_lexical(plan, plan["lexical_streams"])


@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_vector_seed_growth_on_independent_indexes(scenario, size, record_property):
    templates = await request_growth_templates(scenario, size)
    if not templates:
        pytest.skip("the growth pair requires NORA_GRAPH_QUERY_TEMPLATE_URL")
    paths = {}

    async def adjacency(db, scale):
        if scale not in paths:
            foreground = templates[scale].foreground
            assert foreground is not None
            _, requests = await request_cases_from_template(
                replace(scenario, engine=db), foreground,
            )
            paths[scale] = {name: requests[name] for name in ("wake", "review")}
        return await _request_work(db, paths[scale])

    await vector_growth(
        scenario, size, builds=5, record_property=record_property, templates=templates,
        measure_requests=adjacency if size == "large" else None,
    )


async def test_late_foreground_heap_scatter(scenario, record_property):
    import asyncio

    from nora.infra.sql.migrations_runner import prepare_graph_query_schema
    from tests.fixtures.graph_query_axis1 import axis1_search_requests, axis1_vector_requests

    templates = await request_templates("small", real_unit_growth=True)
    if not templates:
        pytest.skip("late foreground needs the persistent synthetic templates")
    readings = {}
    for multiplier, template in templates.items():
        async with request_database(scenario.engine, template) as db:
            world = replace(scenario, engine=db)
            setup = await called_path.build_called_context(world, clock=NOW)
            cases = await request_cases(world, setup, vector_seeded=True, real_unit_growth=True)
            cases = await axis1_search_requests(world, cases)
            cases.update(axis1_vector_requests(world))
            await asyncio.to_thread(
                prepare_graph_query_schema, db.url.render_as_string(hide_password=False),
                reader_indexes=True,
            )
            readings[multiplier] = await _request_work(db, cases, heap_receipt=True)
    growth = _request_growth_receipt(readings[1], readings[10])
    record_property("late_foreground_work", json.dumps({
        "plans": readings, "growth": growth,
        "fixtures": {scale: template.receipt() for scale, template in templates.items()},
    }))
    for name, reading in growth.items():
        assert reading["rows_margin"] >= 0, (name, reading)
        first, grown = reading["buffers"]
        assert grown - first <= reading["rows"][1] + reading["allowance"], (name, reading)


@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_graph_request_path_p95(scenario, size, record_property):
    ceilings_ms = REQUEST_CEILINGS_MS
    variants = {}
    work = {}
    legacy = {}
    templates = await request_foreground_templates(scenario, size)
    for after, multiplier in ((0, 1), (1, 10)):
        template = templates.get(multiplier)
        async with request_database(scenario.engine, template) as db:
            world = replace(scenario, engine=db)
            if template is not None:
                assert template.foreground is not None, template
                setup, cases = await request_cases_from_template(world, template.foreground)
                cut = template.foreground["cut"]
            else:
                await seed_request_history(db, UNIT, size, after=after, multiplier=multiplier)
                if not after:
                    setup = await called_path.build_called_context(world, clock=NOW)
                    cases = await request_cases(world, setup)
                await _analyze_graph_query_tables(db, reader_indexes=True)
                cut = None
            variants[multiplier] = await _p95(cases, more_samples=REQUEST_STABILITY_PATHS)
            work[multiplier] = await _request_work(db, cases)
            legacy[multiplier] = await legacy_request_receipt(db, setup[2], setup[3], cut=cut)
    deltas = {name: variants[10][name] - variants[1][name] for name in ceilings_ms}
    ratios = {multiplier: {
        name: variants[multiplier][name] / prior["p95_ms"]
        for name, prior in readings.get("paths", {}).items() if prior["status"] == "completed"
    } for multiplier, readings in legacy.items()}
    ratio_bounds = {multiplier: {
        name: variants[multiplier][name] / lower
        for name, prior in readings.get("paths", {}).items()
        if (lower := prior.get("p95_lower_bound_ms")) is not None
    } for multiplier, readings in legacy.items()}
    growth = _request_growth_receipt(work[1], work[10])
    record_property(f"{size}_graph_paths", json.dumps({
        "p95_ms": variants, "delta_ms": deltas, "work": work, "growth": growth,
        "legacy": legacy, "post_pre_p95_ratios": ratios, "post_pre_p95_upper_bounds": ratio_bounds,
        "fixtures": {key: template.receipt() for key, template in templates.items()},
    }))
    for name, ceiling in ceilings_ms.items():
        first, larger = variants[1][name], variants[10][name]
        assert first <= ceiling and larger <= ceiling, (name, first, larger)
        assert larger <= max(1.25 * first, first + 10), (name, first, larger)
    for multiplier, measurements in work.items():
        assert measurements["called"]["statements"] <= 20, (multiplier, measurements["called"])
    for multiplier, readings in legacy.items():
        assert readings["status"] == "measured", readings
        assert set(readings["paths"]) == set(ceilings_ms), readings
        for name, path in readings["paths"].items():
            assert path["status"] in {"completed", "censored"}, (multiplier, name, path)
            if path["status"] == "censored":
                assert ratio_bounds[multiplier][name] < 1.0, (multiplier, name, path)
            else:
                samples = WALL_STABILITY_SAMPLES if name in REQUEST_STABILITY_PATHS else 30
                assert path["completed"] == samples, (multiplier, name, path)
    assert all(ratio <= 1.0 for row in ratios.values() for ratio in row.values()), ratios
    _assert_request_work_growth(growth)
