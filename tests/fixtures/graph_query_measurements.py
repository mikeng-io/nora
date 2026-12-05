"""Collect only SQL executed by the measured request and read its plans."""

import asyncio
import json
from contextlib import contextmanager
from contextvars import ContextVar

import sqlalchemy as sa

_request = ContextVar[object | None]("graph_cost_request", default=None)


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


def _plan_work(plan):
    assert not plan.get("Temp Read Blocks", 0) and not plan.get("Temp Written Blocks", 0)
    visits = sum(_visit(node) for node in _nodes(plan) if not node.get("Plans"))
    access = [
        (node["Node Type"], node.get("Index Name"), _visit(node))
        for node in _nodes(plan)
        if node.get("Relation Name") or node.get("Index Name")
    ]
    blocks = sum(plan.get(key, 0) for key in (
        "Shared Hit Blocks", "Shared Read Blocks", "Local Hit Blocks", "Local Read Blocks",
    ))
    return visits, blocks, access


async def _executed_plan(conn, sql, args):
    result = await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, args)
    raw = result.scalar_one()
    return (json.loads(raw) if isinstance(raw, str) else raw)[0]["Plan"]
