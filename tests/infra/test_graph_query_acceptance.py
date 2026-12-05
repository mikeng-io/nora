"""Explicit timing and plan receipts over a verified grow-in-place fixture."""

import json
from dataclasses import replace

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory import wire
from tests.fixtures.graph_query_cases import (
    request_cases_from_template,
    request_foreground_templates,
)
from tests.fixtures.graph_query_growth_pair import request_growth_templates
from tests.fixtures.graph_query_legacy import (
    REQUEST_CEILINGS_MS,
    WALL_STABILITY_SAMPLES,
    legacy_request_receipt,
    legacy_vector_receipt,
)
from tests.fixtures.graph_query_measurements import (
    _assert_request_work_growth,
    _request_growth_receipt,
    _request_timing_receipt,
    _request_work,
)
from tests.fixtures.graph_query_real_shape import measure_real_shape
from tests.fixtures.graph_query_shapes import REQUEST_SHAPES
from tests.fixtures.graph_query_vector_probe import _ROOMS, _time_vector, request_database
from tests.infra.test_retrieval_scope import scenario as scenario

_STATEMENT_CEILINGS = {"called": 20, "debrief": 10}
_VECTOR_PATHS = {f"vector_{label}": label for label in _ROOMS}
_DIRECT_CASES = tuple(
    pytest.param(size, scale, path, id=f"{size}-{scale}x-{path}")
    for size in REQUEST_SHAPES for scale in (1, 10)
    for path in (*REQUEST_CEILINGS_MS, *_VECTOR_PATHS)
)


@pytest.mark.parametrize(
    ("size", "samples"),
    [(size, WALL_STABILITY_SAMPLES) for size in REQUEST_SHAPES],
    ids=tuple(REQUEST_SHAPES),
)
async def test_graph_current_request_path_p95(scenario, size, samples, record_property):
    pair = await request_growth_templates(scenario, size)
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    timing, work = {}, {}
    for scale, template in pair.items():
        foreground = template.foreground
        assert foreground is not None
        async with request_database(scenario.engine, template) as db:
            world = replace(scenario, engine=db)
            _, cases = await request_cases_from_template(world, foreground)
            access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
            lineage = LineagePolicy.from_policy(world.policy, access=access)
            graph = wire.graph_query_engine(db, access, lineage)
            vectors = {
                f"vector_{label}": _time_vector(graph, room) for label, room in _ROOMS.items()
            }
            cases.update(vectors)
            timing[scale] = await _request_timing_receipt(cases, samples)
            work[scale] = await _request_work(db, cases, compare_counter=True)
    growth = _request_growth_receipt(work[1], work[10])
    p95 = {scale: {path: info["p95_ms"] for path, info in records.items()}
           for scale, records in timing.items()}
    record_property(f"{size}_final_head_graph_paths", json.dumps({
        "p95_ms": p95, "timing": timing, "work": work, "growth": growth,
        "fixtures": {scale: template.receipt() for scale, template in pair.items()},
        "layout_proofs": {scale: json.loads(template.foreground["layout_proof"])
                          for scale, template in pair.items()},
    }))
    ceilings = REQUEST_CEILINGS_MS | dict.fromkeys(vectors, 200)
    assert set(ceilings) == set(growth)
    for name, ceiling in ceilings.items():
        first, grown = p95[1][name], p95[10][name]
        assert max(first, grown) <= ceiling, (name, first, grown, ceiling)
        assert grown <= max(1.25 * first, first + 10), (name, first, grown)
    for metrics in work.values():
        for name, limit in _STATEMENT_CEILINGS.items():
            assert metrics[name]["statements"] <= limit, (name, metrics[name])
        for read in metrics.values():
            assert all(p["temp_read"] == p["temp_written"] == 0 for p in read["plans"])
    _assert_request_work_growth(growth)


@pytest.mark.parametrize("embedded", (7655, 9612))
async def test_graph_real_shape_ceilings(scenario, embedded, record_property):
    pair = await request_growth_templates(scenario, "large")
    assert pair, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    await measure_real_shape(scenario, pair[1], embedded, record_property)


@pytest.mark.parametrize(("size", "scale", "path"), _DIRECT_CASES)
async def test_legacy_request_direct_completion(scenario, size, scale, path, record_property):
    templates = await request_foreground_templates(scenario, size)
    assert templates, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the old-reader fixture"
    template = templates[scale]
    foreground = template.foreground
    assert foreground is not None
    async with request_database(scenario.engine, template) as db:
        if room := _VECTOR_PATHS.get(path):
            result = await legacy_vector_receipt(db, paths=(room,), direct=True)
            if result["status"] == "measured":
                result["paths"] = {path: result.pop("rooms")[room]}
        else:
            setup, _ = await request_cases_from_template(replace(scenario, engine=db), foreground)
            result = await legacy_request_receipt(
                db, setup[2], setup[3], cut=foreground["cut"], paths=(path,), direct=True,
            )
    record_property(f"{size}_{scale}_legacy_direct", json.dumps(result))
    assert result["status"] == "measured", result
    assert set(result["paths"]) == {path}
    read = result["paths"][path]
    assert read["samples"] == 10 and read["bound_ms"] == 8000, (path, read)
    assert read["status"] in {"completed", "censored"}, (path, read)


@pytest.mark.parametrize(("size", "scale"), (("small", 10), ("large", 1), ("large", 10)))
async def test_graph_legacy_vector_p95(scenario, size, scale, record_property):
    templates = await request_growth_templates(scenario, size)
    assert templates, "set NORA_GRAPH_QUERY_TEMPLATE_URL to reuse the growth pair"
    async with request_database(scenario.engine, templates[scale]) as db:
        initial = await legacy_vector_receipt(db)
        assert initial["status"] == "measured", initial
        missing_witness = tuple(
            room for room, trial in initial["rooms"].items()
            if trial["status"] == "unknown" and any(
                sample.get("cause") == "no_work_at_deadline" for sample in trial["observations"]
            )
        )
        fallback = await legacy_vector_receipt(db, paths=missing_witness, direct=True) if (
            missing_witness
        ) else None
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
