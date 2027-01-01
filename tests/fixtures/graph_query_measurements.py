"""Collect only SQL executed by the measured request and read its plans."""

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil
from random import Random
from time import perf_counter
from typing import Any

import sqlalchemy as sa

from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS

_request = ContextVar[object | None]("graph_cost_request", default=None)
_Run = Callable[[], Awaitable[object]]
_WARMUPS = 5
#: Ten of them are slower than the 95th of a hundred, so a few hiccups of a machine decide nothing.
WALL_STABILITY_SAMPLES = 200
REQUEST_CEILINGS_MS = {
    "anchors": 100, "exact": 75, "lexical": 200, "walk": 250, "later": 150, "load": 200,
    "retrieval": 1000, "called": 1500, "wake": 1500, "review": 1500,
    "system_as_of": 1000, "sparse_visibility": 500, "common_term": 500,
}


async def _p95(cases: Mapping[Any, _Run]) -> dict[Any, float]:
    samples = await _request_samples(cases, WALL_STABILITY_SAMPLES)
    return {name: _percentile(values, 0.95) for name, values in samples.items()}


async def _request_timing_receipt(cases: Mapping[str, _Run], count: int):
    """Keep each untrimmed wall sample so the tail can be checked independently."""
    samples = await _request_samples(cases, count)
    receipt = {}
    for name, values in samples.items():
        p50 = _percentile(values, 0.50)
        receipt[name] = {
            "samples": len(values),
            "p50_ms": p50,
            "p95_ms": _percentile(values, 0.95),
            "max_ms": max(values),
            "above_p50_plus_60_ms": sum(value > p50 + 60 for value in values),
            "wall_ms": values,
        }
    return receipt


def _percentile(samples, fraction):
    return sorted(samples)[ceil(fraction * len(samples)) - 1]


async def _request_samples(cases: Mapping[Any, _Run], count: int):
    randomizer = Random(71223)
    samples: dict[Any, list[float]] = {name: [] for name in cases}
    order = list(cases)
    for attempt in range(_WARMUPS + count):
        randomizer.shuffle(order)
        for name in order:
            start = perf_counter()
            await cases[name]()
            elapsed = 1000 * (perf_counter() - start)
            if attempt >= _WARMUPS:
                samples[name].append(elapsed)
    return samples


@contextmanager
def _statement_count(engine):
    owner = asyncio.current_task()
    sync_engine = engine.sync_engine
    request = object()
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if (
            conn.engine is sync_engine
            and asyncio.current_task() is owner
            and _request.get() is request
        ):
            statements.append((statement, parameters))

    token = _request.set(request)
    sa.event.listen(sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        sa.event.remove(sync_engine, "before_cursor_execute", record)
        _request.reset(token)


def _nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


def _visit(node):
    return node["Actual Loops"] * (
        node["Actual Rows"]
        + node.get("Rows Removed by Filter", 0)
        + node.get("Rows Removed by Index Recheck", 0)
    )


def _examined_rows(node, *, bitmap_input=False):
    """Count scan visits including independent subplans, with one count per bitmap access."""
    children = node.get("Plans", ())
    bitmap_heap = node["Node Type"] == "Bitmap Heap Scan"
    # A scan's InitPlans and SubPlans do not turn the scan into a join.
    # Count bitmap candidates at their heap scan, including rechecks, once.
    physical_scan = any(key in node for key in ("Relation Name", "Index Name", "CTE Name"))
    local = _visit(node) if not bitmap_input and (physical_scan or not children) else 0
    return local + sum(
        _examined_rows(child, bitmap_input=(bitmap_input or bitmap_heap)
                       and child.get("Parent Relationship") not in {"InitPlan", "SubPlan"})
        for child in children
    )


def _plan_work(plan):
    assert not plan.get("Temp Read Blocks", 0) and not plan.get("Temp Written Blocks", 0)
    visits = _examined_rows(plan)
    access = [
        (node["Node Type"], node.get("Index Name"), _visit(node))
        for node in _nodes(plan)
        if node.get("Relation Name") or node.get("Index Name")
    ]
    blocks = sum(plan.get(key, 0) for key in (
        "Shared Hit Blocks", "Shared Read Blocks", "Local Hit Blocks", "Local Read Blocks",
    ))
    return visits, blocks, access


def _plan_receipt(plan, *, compare_counter=False):
    rows, buffers, access = _plan_work(plan)
    descents = Counter()
    for node in _nodes(plan):
        if name := node.get("Index Name"):
            # PostgreSQL 18 reports the total across loops, including distinct
            # descents within an array predicate. Older plans expose the loops.
            descents[name] += node.get("Index Searches", node["Actual Loops"])
    receipt = {
        "rows": rows,
        "buffers": buffers,
        "access": access,
        "executed_access": [
            (node.get("Relation Name"), node["Node Type"], node.get("Index Name"))
            for node in _nodes(plan)
            if node["Actual Loops"] and (node.get("Relation Name") or node.get("Index Name"))
        ],
        "index_descents": dict(descents),
        "relation_scans": [(node['Relation Name'], node['Node Type'], _visit(node))
                           for node in _nodes(plan) if node.get('Relation Name')],
        # Each row that holds a word of the query, found through the index of words.
        "word_visits": sum(
            _visit(node) for node in _nodes(plan) if node["Node Type"] == "Bitmap Heap Scan"
            and any(part.get("Index Name") == _WORD_INDEX for part in _nodes(node))
        ),
        "join_filter_removals": sum(
            node["Actual Loops"] * node.get("Rows Removed by Join Filter", 0)
            for node in _nodes(plan)
        ),
        "shared_hit": plan.get("Shared Hit Blocks", 0),
        "shared_read": plan.get("Shared Read Blocks", 0),
        "local_hit": plan.get("Local Hit Blocks", 0),
        "local_read": plan.get("Local Read Blocks", 0),
        "temp_read": plan.get("Temp Read Blocks", 0),
        "temp_written": plan.get("Temp Written Blocks", 0),
    }
    for node in _nodes(plan):
        phase = node.get("Subplan Name")
        if phase == "CTE lexical_scope_count":
            streams = [scan for scan in _nodes(node) if scan.get("Relation Name") == "graph_search"]
            receipt["lexical_streams"] = len(streams)
            receipt["lexical_key_visits"] = sum(map(_visit, streams))
            receipt["lexical_scans"] = sorted({
                scan["Node Type"] for scan in streams if _visit(scan)})
            receipt["lexical_keys"] = next(
                _visit(part) for part in _nodes(node) if part["Node Type"] == "Limit"
            )
        elif phase == "CTE vector_scope_count":
            count_rows, count_buffers, _ = _plan_work(node)
            receipt["vector_scope_count"] = {
                "rows": count_rows, "buffers": count_buffers,
                "scans": [{"type": scan["Node Type"], "index": scan.get("Index Name"),
                           "loops": scan["Actual Loops"], "rows": _visit(scan),
                           "heap_fetches": scan.get("Heap Fetches", 0)}
                          for scan in _nodes(node) if scan.get("Relation Name") == "graph_search"],
            }
        elif phase == "CTE ann_vector_candidates":
            ann_rows, ann_buffers, _ = _plan_work(node)
            receipt["ann_shortlist"] = {"rows": ann_rows, "buffers": ann_buffers}
            receipt["ann_rerank"] = {"rows": rows - ann_rows, "buffers": buffers - ann_buffers}
        elif phase in ("CTE outside_window_keys", "CTE outside_window_witnesses"):
            scans = [scan for scan in _nodes(node) if scan.get("Relation Name") == "graph_search"]
            name = phase.removeprefix("CTE ")
            receipt[name] = {"visits": sum(map(_visit, scans)), "scans": len(scans),
                             "buffers": node.get("Shared Hit Blocks", 0)
                             + node.get("Shared Read Blocks", 0)}
    if compare_counter:
        receipt["old_rows"] = sum(_visit(node) for node in _nodes(plan) if not node.get("Plans"))
        if receipt["old_rows"] != rows:
            receipt["scan_shapes"] = [
                {"scan": node["Node Type"], "relation": node["Relation Name"],
                 "index": node.get("Index Name"), "visits": _visit(node),
                 "children": [(part["Node Type"], part.get("Parent Relationship"), _visit(part))
                              for part in node["Plans"]]}
                for node in _nodes(plan) if node.get("Plans") and node.get("Relation Name")
                and _visit(node)
            ]
    return receipt


def _lexical_read_parts(plan):
    # The talks that words are weighed in are read by the same index, and are no part of the scope.
    assert plan["lexical_scans"] == ["Index Only Scan"], plan
    scored = sum(rows for _, idx, rows in plan["access"] if idx == "pk_graph_search")
    return (plan["lexical_key_visits"] - plan.get("outside_window_keys", {}).get("visits", 0),
            scored - plan.get("outside_window_witnesses", {}).get("visits", 0))


async def _request_work(engine, cases, *, heap_receipt=False, compare_counter=False):
    captured = {}
    for name, request in cases.items():
        with _statement_count(engine) as statements:
            answer = await request()
        captured[name] = statements, answer
    if heap_receipt:
        # Flush pending setup and request statistics before sampling heap I/O.
        await engine.dispose()
    measurements = {}
    async with engine.connect() as conn:
        for name, (statements, answer) in captured.items():
            async with conn.begin():
                await conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                before = await _heap_visits(conn) if heap_receipt else 0
                plans = [
                    {"statement": " ".join(sql.split())[:225],
                     **_plan_receipt(await _executed_plan(conn, sql, args),
                                     compare_counter=compare_counter)}
                    for sql, args in statements
                    if sql.lstrip().upper().startswith(("SELECT ", "WITH "))
                ]
                if heap_receipt:
                    await conn.exec_driver_sql("SELECT pg_stat_force_next_flush()")
            assert plans, name
            measurements[name] = {
                "statements": len(statements),
                "rows": sum(plan["rows"] for plan in plans),
                "buffers": sum(plan["buffers"] for plan in plans),
                "plans": plans,
            }
            if isinstance(answer, dict):
                measurements[name]["answer"] = answer
            if heap_receipt:
                async with conn.begin():
                    delta = await _heap_visits(conn) - before
                if 0 <= delta <= measurements[name]["buffers"]:
                    measurements[name]["heap_pages"] = delta
                else:
                    measurements[name]["heap_pages"] = None
                    measurements[name]["concurrent_relation_io"] = delta
    indexes = {index for measurement in measurements.values() for plan in measurement["plans"]
               for index in plan["index_descents"]}
    levels = await _btree_levels(engine, indexes)
    for measurement in measurements.values():
        counts = Counter()
        for plan in measurement["plans"]:
            counts.update(plan["index_descents"])
        measurement["btree"] = {index: {"descents": counts[index], "level": levels[index]}
                                for index in sorted(counts.keys() & levels.keys())}
    return measurements


async def _heap_visits(conn):
    return await conn.scalar(sa.text("""
        SELECT coalesce(sum(heap_blks_hit + heap_blks_read
                            + coalesce(toast_blks_hit + toast_blks_read, 0)), 0)::bigint
          FROM pg_statio_user_tables
    """))


async def _btree_levels(engine, indexes):
    # The diagnostic extension is available in the pinned test image. Roll
    # back its installation so the acceptance fixture has the runtime schema.
    async with engine.connect() as conn:
        transaction = await conn.begin()
        await conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS pageinspect")
        levels = await conn.execute(sa.text("""
            WITH indexes AS MATERIALIZED (
                SELECT c.relname FROM pg_class c JOIN pg_am am ON am.oid = c.relam
                WHERE am.amname = 'btree' AND c.relnamespace = 'public'::regnamespace
                  AND c.relname = ANY(CAST(:names AS text[]))
            ) SELECT indexes.relname, meta.level FROM indexes
              CROSS JOIN LATERAL bt_metap('public.' || quote_ident(indexes.relname)) AS meta
        """), {"names": sorted(indexes)})
        result = dict(levels.all())
        await transaction.rollback()
    return result


def _request_growth_receipt(first, grown):
    receipt = {}
    for name, before in first.items():
        after = grown[name]
        depth = {}
        for index in before["btree"].keys() & after["btree"].keys():
            earlier, later = before["btree"][index], after["btree"][index]
            levels_gained = max(0, later["level"] - earlier["level"])
            # Extra descents must fit the ordinary growth allowance themselves.
            matched = min(earlier["descents"], later["descents"])
            depth[index] = {"1x": earlier, "10x": later, "levels_gained": levels_gained,
                            "extra_pages": matched * levels_gained}
        allowance = sum(reading["extra_pages"] for reading in depth.values())
        receipt[name] = {
            "rows": [before["rows"], after["rows"]],
            "buffers": [before["buffers"], after["buffers"]],
            "index_depth": depth,
            "allowance": allowance,
            "rows_margin": 1.25 * before["rows"] - after["rows"],
            "buffers_margin": 1.25 * before["buffers"] + allowance - after["buffers"],
            "page_comparison": _portable_page_comparison(*(
                {"executed_access": [scan for plan in reading["plans"]
                                     for scan in plan["executed_access"]]}
                for reading in (before, after))),
        }
    return receipt


def _assert_request_work_growth(growth, since_halfway=None):
    """Hold pages to 1x where the plan is the same, and to those halfway in every path."""
    for name, reading in growth.items():
        assert reading["rows_margin"] >= 0, (name, "rows", reading)
        if since_halfway is None or reading["page_comparison"] == "same family":
            assert reading["buffers_margin"] >= 0, (name, "buffers", reading)
    if since_halfway is not None:
        assert since_halfway.keys() == growth.keys()
        _assert_request_work_growth(since_halfway)


def _portable_page_comparison(first, grown):
    """Compare pages only between executed plans with the same kind of access."""
    def families(reading):
        return {(relation, "index" if index or kind == "Bitmap Heap Scan" else kind)
                for relation, kind, index in reading["executed_access"] if relation}

    before, after = families(first), families(grown)
    if before == after:
        return "same family"
    return "1x table scan" if any(kind == "Seq Scan" for _, kind in before) else (
        "different plan families")


def _assert_portable_plan(plan):
    assert not any(relation == "graph_search" and kind == "Seq Scan"
                   for relation, kind, _ in plan["executed_access"]), plan
    assert plan["temp_read"] == plan["temp_written"] == 0, plan


_WORD_INDEX = "idx_graph_search_words"
_LEXICAL_INDEX = "idx_graph_search_lexical_room_time"
_SEARCH_SCOPE_INDEX = "idx_graph_search_scope"


def _assert_portable_lexical(plan, room_keys):
    # A small exact scope can use either native index to read its key stream.
    assert {_LEXICAL_INDEX, _SEARCH_SCOPE_INDEX} & {
        name for _, _, name in plan["executed_access"]
    }, plan
    assert plan["lexical_keys"] <= LEXICAL_SCOPE_ROWS + 1, plan
    key_visits = plan["lexical_key_visits"]
    assert key_visits <= LEXICAL_SCOPE_ROWS + room_keys + 1, plan
    graph_visits = sum(rows for name, _, rows in plan["relation_scans"] if name == "graph_search")
    # How many rows hold a word is no part of the scope; only its growth is held.
    assert graph_visits - key_visits - plan["word_visits"] <= LEXICAL_SCOPE_ROWS, plan


async def _executed_plan(conn, sql, args):
    result = await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, args)
    raw = result.scalar_one()
    return (json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]
