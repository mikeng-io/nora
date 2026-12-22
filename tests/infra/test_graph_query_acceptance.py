"""Explicit timing and plan receipts over a verified grow-in-place fixture."""

import asyncio
import json
import re
from dataclasses import replace
from datetime import timedelta
from functools import partial

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.migrations_runner import prepare_graph_query_schema
from nora.memory import GraphReadBudget, GraphReadTime, wire
from nora.memory.adapters.query_engine_search import OUTSIDE_SEED_KEYS, _permitted_room_keys
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS, LEXICAL_SCOPE_ROWS, SeedWindow
from tests.fixtures.graph_query_axis1 import (
    axis1_lexical_case,
    axis1_requests_from_template,
    axis1_vector_requests,
)
from tests.fixtures.graph_query_called_oracle import check_seed_walk_budget
from tests.fixtures.graph_query_cases import request_cases_from_template
from tests.fixtures.graph_query_exact_scope import exact_scope_requests, exact_scope_templates
from tests.fixtures.graph_query_growth_pair import (
    populate_in_window_search_cohort,
    request_growth_templates,
)
from tests.fixtures.graph_query_legacy import (
    REQUEST_CEILINGS_MS,
    WALL_STABILITY_SAMPLES,
    legacy_request_receipt,
    legacy_vector_receipt,
)
from tests.fixtures.graph_query_measurements import (
    _assert_request_work_growth,
    _executed_plan,
    _lexical_read_parts,
    _nodes,
    _request_growth_receipt,
    _request_timing_receipt,
    _request_work,
    _statement_count,
)
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_real_shape import measure_real_shape
from tests.fixtures.graph_query_seed_census import seed_census
from tests.fixtures.graph_query_shapes import REQUEST_SHAPES
from tests.fixtures.graph_query_templates import persistent_fixture_url
from tests.fixtures.graph_query_vector_probe import (
    _ROOMS,
    _VECTOR_INDEX,
    _remove_vector_index,
    fixture_vector_index_ddl,
    request_database,
)
from tests.infra.test_graph_query_lexical import QUERY, _fill
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, READ, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

_STATEMENT_CEILINGS = {"called": 20}
_VECTOR_PATHS = {f"vector_{label}": label for label in _ROOMS}
_FIXED_VECTOR_SCOPES = {
    "vector_restricted_derived_681": 681, "vector_exact_3000": 3_000, "vector_exact_7655": 7_655,
}
_DIRECT_CASES = tuple(
    pytest.param(size, scale, path, id=f"{size}-{scale}x-{path}")
    for size in REQUEST_SHAPES for scale in (1, 10)
    for path in (*REQUEST_CEILINGS_MS, *_VECTOR_PATHS)
)


async def _real_lexical_scope(scenario, searchable, record_property, *, preflight=False):
    await _fill(scenario, searchable - 1, varied=True)
    await scenario.item("real-lexical-hit", QUERY)
    await asyncio.to_thread(
        prepare_graph_query_schema, scenario.engine.url.render_as_string(hide_password=False),
        reader_indexes=True,
        # As in test_graph_query_lexical: an unflushed commit hides its page from VACUUM.
        session_settings={"synchronous_commit": "on"},
    )
    async with scenario.engine.connect() as conn:
        count = await conn.scalar(sa.text("""
            SELECT count(*) FROM graph_search WHERE unit=:unit AND lineage_room=''
        """), {"unit": UNIT})
    assert count == searchable
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    graph = wire.graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(32, 128, 8, 128, 32, 12)
    terms = {
        "rare": QUERY,
        "common": "shared orchard delivery note",
        "none": "xylophone krypton vulcanization",
        "long": "shared orchard delivery note exceptional explanatory wording "
                "with several paragraphs about astronomical calibration and instruments",
    }
    expected = "ok" if searchable <= LEXICAL_SCOPE_ROWS else "partial"
    time = GraphReadTime(AT, event_ceiling=AT, seed_window=SeedWindow(AT - timedelta(days=180), AT))

    async def lexical(term, ids):
        async with graph.open_audience(READ, frozenset(), time, budget) as read:
            result = await read.lexical(term)
        assert result.status == expected
        assert tuple(row.graph_id for row in result.values) == ids

    cases = {}
    async with scenario.engine.connect() as conn:
        for name, term in terms.items():
            oracle = tuple(await conn.scalars(sa.text("""
                SELECT graph_id FROM (
                    SELECT graph_id, text FROM graph_search WHERE unit=:unit
                    ORDER BY coalesce(occurred_at, asserted_at) DESC, graph_id LIMIT :scope
                ) scoped WHERE text % :term
                ORDER BY similarity(text, :term) DESC, graph_id LIMIT :limit
            """), {"unit": UNIT, "scope": LEXICAL_SCOPE_ROWS, "term": term, "limit": budget.rows}))
            cases[name] = partial(lexical, term, oracle)
    census = await seed_census(scenario.engine, cases)
    record_property("seed_scope_preflight", json.dumps(census, default=str))
    for row in census.values():
        [seed] = row["seeds"]
        assert seed["in_window_keys"] == searchable and not row["failed"], row
    if preflight:
        return
    timing = await _request_timing_receipt(cases, WALL_STABILITY_SAMPLES)
    work = await _request_work(scenario.engine, cases)
    record_property("real_lexical", json.dumps({
        "searchable": searchable, "status": expected, "timing": timing, "work": work,
    }))
    assert max(result["p95_ms"] for result in timing.values()) <= 200, timing
    async with graph.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        room_keys = _permitted_room_keys(read._audience.scope)
    for reading in work.values():
        plan, = (plan for plan in reading["plans"] if "lexical_scope_count" in plan["statement"])
        count, score = _lexical_read_parts(plan)
        assert count <= min(searchable, LEXICAL_SCOPE_ROWS) + len(room_keys) + 1, plan
        assert score <= min(searchable, LEXICAL_SCOPE_ROWS), plan


@pytest.mark.parametrize("searchable", (7655, LEXICAL_SCOPE_ROWS, LEXICAL_SCOPE_ROWS + 1))
async def test_graph_real_lexical_scope_preflight(scenario, searchable, record_property):
    await _real_lexical_scope(scenario, searchable, record_property, preflight=True)


@pytest.mark.parametrize("searchable", (7655, LEXICAL_SCOPE_ROWS, LEXICAL_SCOPE_ROWS + 1))
async def test_graph_real_lexical_scope_budget_p95(scenario, searchable, record_property):
    await _real_lexical_scope(scenario, searchable, record_property)


async def test_build_small_real_unit_growth_pair(scenario, record_property):
    pair = await request_growth_templates(scenario, "small", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to persist the real-unit pair"
    record_property("real_unit_layout", json.dumps({
        scale: template.receipt() | {"foreground": template.foreground}
        for scale, template in pair.items()
    }))


async def test_axis1_lexical_ceiling_bounds_newest_sample_before_budget(scenario, record_property):
    pair = await request_growth_templates(scenario, "small", real_unit_growth=True)
    async with request_database(scenario.engine, pair[10]) as db:
        world = replace(scenario, engine=db)
        await populate_in_window_search_cohort(db, 10)
        async with db.connect() as conn:
            later = await conn.scalar(sa.text("""
                SELECT count(*) FROM graph_search
                WHERE unit = :unit AND coalesce(occurred_at, asserted_at) > :clock
            """), {"unit": UNIT, "clock": NOW})
        assert later > LEXICAL_SCOPE_ROWS
        read, expected = await axis1_lexical_case(world, above_budget=True)
        assert expected, "the older, eligible window contains a matching row"
        with _statement_count(db) as statements:
            await read()
        async with db.connect() as conn:
            sql, args = next(entry for entry in statements if "lexical_scope_count" in entry[0])
            plan = await _executed_plan(conn, sql, args)
            bounds = [
                (node["Node Type"], node.get("Index Cond"), node["Actual Rows"])
                for node in _nodes(plan)
                if node.get("Index Name") == "idx_graph_search_lexical_room_time"
                and node["Actual Loops"] and node["Actual Rows"]
            ]
        record_property("event_ceiling_bounds", json.dumps({
            "rows_after_ceiling": later, "oracle": expected, "scans": bounds,
        }))
        assert bounds and all(
            kind == "Index Only Scan" and cond
            and re.search(r"COALESCE\(occurred_at, asserted_at\)\)*\s*<=", cond)
            for kind, cond, _ in bounds
        ), bounds


async def test_axis1_unceiled_lexical_uses_newest_sample(scenario, record_property):
    pair = await request_growth_templates(scenario, "small", real_unit_growth=True)
    async with request_database(scenario.engine, pair[10]) as db:
        read, expected = await axis1_lexical_case(replace(scenario, engine=db), None,
                                                above_budget=True)
        assert "measure-lexical" not in expected
        await read()
    record_property("unceiled_newest_sample", json.dumps({
        "status": "partial", "cause": "lexical_breadth", "oracle": expected,
    }))


pytestmark = [
    pytest.mark.usefixtures("graph_query_provenance"),
    pytest.mark.skipif(
        persistent_fixture_url() is None,
        reason="named graph acceptance requires NORA_GRAPH_QUERY_TEMPLATE_URL",
    ),
]


async def _axis1(
    scenario, size, samples, cohort, record_property, *, preflight=False, walk_control=False,
    rows_only=False,
):
    pair = await request_growth_templates(scenario, size, real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    timing, work, derived, census, walks = {}, {}, {}, {}, {}
    search = {"lexical", "common_term", "called", "retrieval", "sparse_visibility"}
    above_budget = cohort == "above_budget"
    for scale, template in pair.items():
        foreground = template.foreground
        assert foreground is not None
        async with request_database(scenario.engine, template) as db:
            world = replace(scenario, engine=db)
            if above_budget:
                derived[scale] = await populate_in_window_search_cohort(db, scale)
            _, cases = await axis1_requests_from_template(
                world, foreground, above_budget=above_budget,
                check_called_profiles=not above_budget, check_linked_evidence=not above_budget,
            )
            if above_budget:
                _, positive = await axis1_requests_from_template(
                    world, foreground, above_budget=True,
                )
                reads = {"called": "room-claim", "retrieval": "measure-evidence"}
                walks[scale] = {}
                for name, linked in reads.items():
                    result, saturated = await check_seed_walk_budget(
                        db, cases[name], UNIT, "fixture-model",
                        linked=linked if walk_control else None,
                    )
                    ids = tuple(row.graph_id for row in result.rows)
                    walks[scale][name] = {
                        "saturated": saturated, "ids": ids, "status": result.status,
                        "limits": result.limits, "cause": result.cause,
                    }
                    if not saturated:
                        cases[name] = positive[name]
            vectors = axis1_vector_requests(world)
            cases.update(vectors)
            if above_budget:
                seeded = search | vectors.keys()
                cases = {name: case for name, case in cases.items() if name in seeded}
            census[scale] = await seed_census(db, cases)
            if preflight:
                continue
            assert not {name: row["failed"] for name, row in census[scale].items()
                        if row["failed"]}, census[scale]
            if not rows_only:
                timing[scale] = await _request_timing_receipt(cases, samples)
            work[scale] = await _request_work(db, cases, compare_counter=True)
    record_property("seed_scope_preflight", json.dumps({
        "size": size, "cohort": cohort, "census": census, "derived": derived,
        "templates": {scale: t.receipt() for scale, t in pair.items()}, "walks": walks,
    }, default=str))
    if preflight:
        return
    growth = _request_growth_receipt(work[1], work[10])
    p95 = {scale: {path: info["p95_ms"] for path, info in records.items()}
           for scale, records in timing.items()}
    record_property(f"{size}_{cohort}_graph_paths", json.dumps({
        "p95_ms": p95, "timing": timing, "work": work, "growth": growth,
        "fixtures": {scale: template.receipt() for scale, template in pair.items()},
        "layout_proofs": {scale: json.loads(template.foreground["layout_proof"])
                          for scale, template in pair.items()},
        "derived_in_window": derived,
    }))
    for metrics in work.values():
        for name, limit in _STATEMENT_CEILINGS.items():
            if name in metrics:
                assert metrics[name]["statements"] <= limit, (name, metrics[name])
        for read in metrics.values():
            assert all(p["temp_read"] == p["temp_written"] == 0 for p in read["plans"])
            for plan in read["plans"]:
                _assert_lexical_work(plan)
        for path in vectors if above_budget else ():
            assert any(index == _VECTOR_INDEX for plan in metrics[path]["plans"]
                       for _, _, index in plan["executed_access"]), (path, metrics[path])
            count, = [p for p in metrics[path]["plans"] if "vector_scope_count" in p]
            _assert_index_only_vector_count(count, EXACT_VECTOR_SCOPE_ROWS + 1)
            assert sum(rows for relation, _, rows in count["relation_scans"]
                       if relation == "graph_search") <= (
                           EXACT_VECTOR_SCOPE_ROWS + len(count["vector_scope_count"]["scans"])
                           + count.get("outside_window_keys", {}).get("visits", 0)
                           + count.get("outside_window_witnesses", {}).get("visits", 0)
                       ), count
    paired = {name: row for name, row in growth.items()
              if above_budget or name not in search | vectors.keys()}
    if rows_only:
        for name, row in paired.items():
            assert row["rows_margin"] >= 0, (name, row)
        return
    ceilings = REQUEST_CEILINGS_MS | dict.fromkeys(vectors, 200)
    for name in growth:
        ceiling = ceilings[name]
        first, grown = p95[1][name], p95[10][name]
        assert max(first, grown) <= ceiling, (name, first, grown, ceiling)
        if name in paired:
            assert grown <= max(1.25 * first, first + 10), (name, first, grown)
    for name in vectors if above_budget else ():
        first, grown = growth[name]["buffers"]
        assert grown <= 1.25 * first, (name, first, grown)
    _assert_request_work_growth(paired)


@pytest.mark.parametrize("cohort", ("ordinary", "above_budget"))
@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_graph_request_seed_preflight(scenario, size, cohort, record_property):
    await _axis1(scenario, size, None, cohort, record_property, preflight=True)


@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_above_budget_seed_cap_keeps_walk_rows_partial(scenario, size, record_property):
    await _axis1(scenario, size, None, "above_budget", record_property, preflight=True,
                 walk_control=True)


@pytest.mark.parametrize("cohort", ("ordinary", "above_budget"))
@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_graph_current_request_path_p95(scenario, size, cohort, record_property):
    await _axis1(scenario, size, WALL_STABILITY_SAMPLES, cohort, record_property)


@pytest.mark.parametrize("cohort", ("ordinary", "above_budget"))
@pytest.mark.parametrize("size", tuple(REQUEST_SHAPES))
async def test_graph_seed_window_request_rows(scenario, size, cohort, record_property):
    await _axis1(scenario, size, None, cohort, record_property, rows_only=True)


def _assert_index_only_vector_count(plan, expected_keys):
    scan, = plan["vector_scope_count"]["scans"]
    assert scan == {
        "type": "Index Only Scan", "index": "idx_graph_search_vector_room_time",
        "loops": 1, "rows": expected_keys, "heap_fetches": 0,
    }, plan


def _assert_lexical_work(plan):
    if keys := plan.get("outside_window_keys"):
        assert keys["visits"] <= OUTSIDE_SEED_KEYS + keys["scans"] + 1, plan
    if checked := plan.get("outside_window_witnesses"):
        assert checked["visits"] <= OUTSIDE_SEED_KEYS, plan
    if "lexical_streams" not in plan:
        return
    count, score = _lexical_read_parts(plan)
    assert plan["lexical_keys"] <= LEXICAL_SCOPE_ROWS + 1, plan
    assert count <= LEXICAL_SCOPE_ROWS + plan["lexical_streams"] + 1, plan
    assert score <= LEXICAL_SCOPE_ROWS, plan


async def _fixed_scope(scenario, record_property, *, preflight=False):
    pair = await exact_scope_templates(scenario)
    timing, work, oracles, census = {}, {}, {}, {}
    for scale, template in pair.items():
        async with request_database(scenario.engine, template) as db:
            await asyncio.to_thread(
                prepare_graph_query_schema, db.url.render_as_string(hide_password=False),
                reader_indexes=True,
            )
            cases, oracles[scale] = await exact_scope_requests(replace(scenario, engine=db))
            census[scale] = await seed_census(db, cases)
            if preflight:
                continue
            timing[scale] = await _request_timing_receipt(cases, WALL_STABILITY_SAMPLES)
            work[scale] = [await _request_work(db, cases, compare_counter=True)]
            for _ in range(4):
                definition = await _remove_vector_index(db)
                async with db.begin() as conn:
                    await fixture_vector_index_ddl(conn, definition)
                work[scale].append(await _request_work(db, cases, compare_counter=True))
    assert oracles[1] == oracles[10]
    record_property("seed_scope_preflight", json.dumps({
        "scope": census, "templates": {scale: t.receipt() for scale, t in pair.items()},
    }, default=str))
    for scale in census.values():
        for name, row in scale.items():
            [seed] = row["seeds"]
            assert not row["failed"] and seed["branch"] == "exact", (name, row)
            if name in _FIXED_VECTOR_SCOPES:
                assert seed["in_window_keys"] == _FIXED_VECTOR_SCOPES[name], (name, row)
    if preflight:
        return
    growth = [_request_growth_receipt(first, grown)
              for first, grown in zip(work[1], work[10], strict=True)]
    record_property("fixed_scope_growth", json.dumps({
        "oracle": oracles, "timing": timing, "work": work, "growth": growth,
        "fixtures": {scale: template.receipt() | {"foreground": template.foreground}
                     for scale, template in pair.items()},
    }))
    for name in timing[1]:
        ceiling = 500 if name == "lexical_common_all_rooms" else 200
        first, grown = (timing[scale][name]["p95_ms"] for scale in (1, 10))
        assert max(first, grown) <= ceiling, (name, first, grown, ceiling)
        assert grown <= max(1.25 * first, first + 10), (name, first, grown)
        for scale in (1, 10):
            plans = [plan for build in work[scale] for plan in build[name]["plans"]]
            assert all(p["temp_read"] == p["temp_written"] == 0 for p in plans)
            if name.startswith("vector"):
                assert not any(index == _VECTOR_INDEX for p in plans
                               for _, _, index in p["executed_access"]), (name, scale, plans)
                for plan in plans:
                    if "vector_scope_count" not in plan:
                        continue
                    scope_size = _FIXED_VECTOR_SCOPES[name]
                    _assert_index_only_vector_count(plan, scope_size)
                    search_visits = sum(rows for relation, _, rows in plan["relation_scans"]
                                        if relation == "graph_search")
                    assert scope_size <= search_visits <= 2 * scope_size + 128, plan
            else:
                for plan in plans:
                    _assert_lexical_work(plan)
            if scale == 10:
                assert all((relation, kind) != ("graph_search", "Seq Scan")
                           for p in plans for relation, kind, _ in p["executed_access"]), (
                               name, plans,
                           )
    for build in growth:
        _assert_request_work_growth(build)


async def test_graph_exact_search_fixed_scope_preflight(scenario, record_property):
    await _fixed_scope(scenario, record_property, preflight=True)


async def test_graph_exact_search_work_with_fixed_scope(scenario, record_property):
    await _fixed_scope(scenario, record_property)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_graph_real_shape_ceilings(scenario, embedded, record_property):
    pair = await request_growth_templates(scenario, "large", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_graph_original_window_preflight(scenario, embedded, record_property):
    pair = await request_growth_templates(scenario, "large", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property, preflight=True)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_graph_in_window_real_shape_preflight(scenario, embedded, record_property):
    pair = await request_growth_templates(scenario, "large", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property,
                             in_window=True, preflight=True)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_graph_in_window_real_shape_ceilings(scenario, embedded, record_property):
    pair = await request_growth_templates(scenario, "large", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property, in_window=True)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_full_in_window_called_seed_budget_leaves_linked_room_claim_out(
    scenario, embedded, record_property,
):
    pair = await request_growth_templates(scenario, "large", real_unit_growth=True)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property, in_window=True,
                             preflight=True, linked_claim_control=True)


@pytest.mark.parametrize(("size", "scale", "path"), _DIRECT_CASES)
async def test_legacy_request_direct_completion(scenario, size, scale, path, record_property):
    templates = await request_growth_templates(scenario, size, real_unit_growth=True)
    assert templates, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the old-reader fixture"
    template = templates[scale]
    foreground = template.foreground
    assert foreground is not None
    async with request_database(scenario.engine, template) as db:
        if room := _VECTOR_PATHS.get(path):
            result = await legacy_vector_receipt(
                db, paths=(room,), direct=True, real_unit_growth=True,
            )
            if result["status"] == "measured":
                result["paths"] = {path: result.pop("rooms")[room]}
        else:
            setup, _ = await request_cases_from_template(replace(scenario, engine=db), foreground)
            result = await legacy_request_receipt(
                db, setup[2], setup[3], cut=foreground["cut"], paths=(path,), direct=True,
                real_unit_growth=True,
            )
    record_property(f"{size}_{scale}_legacy_direct", json.dumps(result))
    assert result["status"] == "measured", result
    assert set(result["paths"]) == {path}
    read = result["paths"][path]
    assert read["samples"] == 10 and read["bound_ms"] == 8000, (path, read)
    assert read["status"] in {"completed", "censored"}, (path, read)


_LEGACY_PAIRS = tuple((size, scale) for size in REQUEST_SHAPES for scale in (1, 10))


@pytest.mark.parametrize(("size", "scale"), _LEGACY_PAIRS)
async def test_graph_legacy_request_p95(scenario, size, scale, record_property):
    templates = await request_growth_templates(scenario, size, real_unit_growth=True)
    assert templates, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    template = templates[scale]
    foreground = template.foreground
    assert foreground is not None
    async with request_database(scenario.engine, template) as db:
        setup, _ = await request_cases_from_template(replace(scenario, engine=db), foreground)
        read = partial(
            legacy_request_receipt, db, setup[2], setup[3], cut=foreground["cut"],
            real_unit_growth=True,
        )
        initial = await read()
        assert initial["status"] == "measured", initial
        assert set(initial["paths"]) == set(REQUEST_CEILINGS_MS)
        missing_witness = _missing_legacy_witness(initial["paths"])
        fallback = await read(paths=missing_witness, direct=True) if missing_witness else None
    record_property(f"{size}_{scale}_legacy_request", json.dumps({
        "initial": initial, "fallback": fallback, "fixture": template.receipt(),
        "completeness_differs": dict.fromkeys(
            ("lexical", "common_term"), "Whole-scope ranking versus newest-key partial ranking.",
        ),
    }))
    if fallback:
        assert fallback["status"] == "measured", fallback
        assert set(fallback["paths"]) == set(missing_witness)


def _missing_legacy_witness(readings):
    return tuple(
        name for name, trial in readings.items()
        if trial["status"] == "unknown" and any(
            sample.get("cause") == "no_work_at_deadline" for sample in trial["observations"]
        )
    )


@pytest.mark.parametrize(("size", "scale"), _LEGACY_PAIRS)
async def test_graph_legacy_vector_p95(scenario, size, scale, record_property):
    templates = await request_growth_templates(scenario, size, real_unit_growth=True)
    assert templates, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    async with request_database(scenario.engine, templates[scale]) as db:
        read = partial(legacy_vector_receipt, db, real_unit_growth=True)
        initial = await read()
        assert initial["status"] == "measured", initial
        missing_witness = _missing_legacy_witness(initial["rooms"])
        fallback = await read(paths=missing_witness, direct=True) if missing_witness else None
    record_property(f"{size}_{scale}_legacy_vector", json.dumps({
        "initial": initial, "fallback": fallback,
    }))
    assert set(initial["rooms"]) == set(_ROOMS)
    if fallback:
        assert fallback["status"] == "measured", fallback
        assert set(fallback["rooms"]) == set(missing_witness)
    for room, trial in initial["rooms"].items():
        assert trial["samples"] == 5 and trial["bound_ms"] == 200, (room, trial)
        if room in missing_witness:
            direct = fallback["rooms"][room]
            assert direct["samples"] == 10 and direct["bound_ms"] == 8000, (room, direct)
            assert direct["status"] in {"completed", "censored"}, (room, direct)
        elif trial["status"] == "completed":
            assert trial["completed"] == WALL_STABILITY_SAMPLES, (room, trial)
        else:
            assert trial["status"] == "censored" and trial["censored"] == 5, (room, trial)
