"""Bounded lexical seeds agree with an exact admitted-scope oracle."""
import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.migrations_runner import prepare_graph_query_schema
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.adapters.query_engine_search import (
    OUTSIDE_SEED_KEYS,
    _lexical_key_count,
    _newest_lexical_scope,
    _window_candidates,
)
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, SeedWindow
from nora.memory.domain.retrieval import RetrievalScope
from nora.memory.wire import graph_query_engine
from tests.fixtures.graph_query_measurements import (
    _executed_plan,
    _lexical_read_parts,
    _nodes,
    _plan_work,
    _request_work,
    _statement_count,
)
from tests.infra.test_graph_query_cost import _measure, _sql
from tests.infra.test_retrieval_scope import AT, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

QUERY = "zebra quartz harmonica needle"
BUDGET = GraphReadBudget(20, 40, 4, 20, 1, 10)


async def _fill(scenario, count, *, varied=False, spaced=False):
    for first in range(1, count + 1, 300):
        async with scenario.engine.begin() as conn:
            params = {"unit": UNIT, "room": ROOM, "first": first,
                        "last": min(first + 299, count), "at": AT - timedelta(days=2),
                        "varied": varied, "spaced": spaced}
            await conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind, table_name)
                SELECT 'unmatched-' || n, :unit, 'aggregate', 'graph_exchange'
                FROM generate_series(CAST(:first AS int), CAST(:last AS int)) n
            """), params)
            await conn.execute(sa.text("""
                INSERT INTO graph_exchange (
                    platform, conversation_id, first_ts, first_id, last_ts, last_id,
                    text, members, unit, graph_id, origin_room, occurred_at,
                    valid_from, kind, basis, writer
                ) SELECT 'signal', :room,
                         (extract(epoch FROM CAST(:at AS timestamptz))*1000)::bigint + n,
                         n,
                         (extract(epoch FROM CAST(:at AS timestamptz))*1000)::bigint + n,
                         n,
                         CASE WHEN :varied AND n%3=0 THEN
                             'shared orchard delivery note ' || left(md5(n::text), 5)
                         WHEN :varied THEN 'ordinary synthetic filler ' || md5(n::text)
                         ELSE 'ordinary synthetic filler note' END,
                         ARRAY['synthetic-r1-' || n],
                         :unit, 'unmatched-' || n, :room,
                         CAST(:at AS timestamptz) + CASE WHEN :spaced THEN n ELSE 0 END
                             * interval '1 second',
                         CAST(:at AS timestamptz) + CASE WHEN :spaced THEN n ELSE 0 END
                             * interval '1 second',
                         'aggregate', 'computed', 'fixture'
                FROM generate_series(CAST(:first AS int), CAST(:last AS int)) n
            """), params)


@pytest.mark.parametrize(("case", "fill"), (
    ("rare", 60), ("common", 60), ("none", 60), ("long", 60), ("newest", 60),
    ("oldest", 60), ("denied", 60), ("real-cut", 7654), ("just-under", 12998),
    ("real-bound", 12999), ("just-over", 12999),
))
async def test_lexical_seed_returns_admitted_oracle(scenario, case, fill, record_property):
    await _fill(scenario, fill)
    if case == "common":
        for i in range(5):
            await scenario.exchange(f"common-{i}", QUERY + f" followup {i}",
                                at=AT - timedelta(hours=9))
    if case == "denied":
        # The SQL pushdown permits empty lineage, but full admission rejects
        # this other room's sealed DM exchange despite its higher trigram score.
        denied_lineage = Lineage.of({ROW: (message("signal:denied-direct-room"),)}).to_json()
        await scenario.exchange("denied", QUERY, at=AT - timedelta(days=5), dm=True,
                                room="denied-direct-room", lineage=denied_lineage)
    if case == "just-over":
        await scenario.exchange("too-old", QUERY, at=AT - timedelta(days=5))
    if case != "none":
        body = QUERY + " update" if case in ("denied", "just-over") else QUERY
        stamp = AT - (timedelta(days=3) if case == "oldest" else timedelta(minutes=1))
        await scenario.exchange("admitted", body, at=stamp)
    query = QUERY + " assorted " + " alphabet" * 8 if case == "long" else QUERY
    async with scenario.engine.connect() as conn:
        oracle = (await conn.scalars(sa.text("""
            WITH newest AS MATERIALIZED (
                SELECT graph_id, text FROM graph_search WHERE unit=:unit
                ORDER BY coalesce(occurred_at, asserted_at) DESC, graph_id LIMIT 13000
            )
            SELECT graph_id FROM newest WHERE graph_id <> 'denied' AND text % :query
            ORDER BY similarity(text, :query) DESC, graph_id LIMIT 1
        """), {"unit": UNIT, "query": query})).all()
        footprint = (await conn.execute(sa.text("""
            SELECT count(*), count(*) FILTER (WHERE lineage_room='')
            FROM graph_search WHERE unit=:unit
        """), {"unit": UNIT})).one()
    assert oracle == ([] if case == "none" else ["admitted"])
    assert footprint[1] > BUDGET.candidates
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )
    async with engine.open_audience(READ, frozenset(), GraphReadTime(AT), BUDGET) as read:
        result = await read.lexical(query)
    ids = [r.graph_id for r in result.values]
    expected_status = "partial" if case == "just-over" else "ok"
    record_property(case, {"expected": oracle, "actual": ids, "status": result.status,
                           "searchable": footprint[0]})
    assert (ids, result.status) == (oracle, expected_status)
    if expected_status == "partial":
        assert result.stop is not None and result.stop.bound == "breadth"


async def test_lexical_unscoped_above_budget_is_unavailable(scenario):
    await _fill(scenario, 13001)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )
    for open_read in (engine.open_mechanical, engine.open_operator):
        async with open_read(UNIT, GraphReadTime(AT), BUDGET) as read:
            result = await read.lexical(QUERY)
        assert not result.values and result.status == "unavailable"
        assert result.cause == "lexical_all_rooms_index_unavailable"


async def test_lexical_system_time_is_unavailable_without_history_index(scenario):
    await scenario.exchange("current-lexical-only", QUERY)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )
    past = GraphReadTime(AT, system_at=AT - timedelta(days=1))
    async with engine.open_audience(READ, frozenset(), past, BUDGET) as read:
        result = await read.lexical(QUERY)
    assert result.status == "unavailable" and result.cause == "history_search_index_unavailable"
    assert not result.values


async def test_lexical_exact_scoring_does_not_rescan_for_absent_room_keys(scenario):
    await _fill(scenario, 7_654, varied=True)
    await scenario.exchange("exact-lexical-control", QUERY)
    await asyncio.to_thread(
        prepare_graph_query_schema, scenario.engine.url.render_as_string(hide_password=False),
        reader_indexes=True,
    )
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )

    async def search():
        async with engine.open_audience(READ, frozenset(), GraphReadTime(AT), BUDGET) as read:
            result = await read.lexical(QUERY)
        assert result.status == "ok"
        assert [row.graph_id for row in result.values] == ["exact-lexical-control"]

    work = await _request_work(scenario.engine, {"lexical": search})
    plan, = (plan for plan in work["lexical"]["plans"]
             if "lexical_scope_count" in plan["statement"])
    counted, scored = _lexical_read_parts(plan)
    assert counted <= 7_655 and scored <= 7_655, plan


async def test_newest_lexical_sample_merges_room_keys_with_bounded_lookahead(scenario,
                                                                          record_property):
    rows = 32_768
    rooms = frozenset(f"room:{index}" for index in range(32))
    scope = RetrievalScope(UNIT, ROOM, False, frozenset(), frozenset(), None, {},
                           search_rooms=rooms)
    async with scenario.engine.begin() as conn:
        # Seed the derived plane directly. Oracle and real read tests exercise admission.
        args = {"unit": UNIT, "rows": rows}
        await conn.execute(sa.text("""
            INSERT INTO registry(id, unit, kind, table_name)
            SELECT 'merge-case:' || n, :unit, 'item', 'messages'
            FROM generate_series(1, CAST(:rows AS integer)) n
        """), args)
        await conn.execute(sa.text("""
            INSERT INTO graph_search
                (graph_id, unit, text, table_name, exposure, excluded_identities,
                 lineage, occurred_at, asserted_at)
            SELECT 'merge-case:' || n, :unit, 'common lexical text', 'messages', 'internal',
                   ARRAY[]::text[],
                   jsonb_build_array(jsonb_build_array('message', null, 'room:' || n%32)),
                   to_timestamp(1700000000 + n/5),
                   to_timestamp(1700000000 + n/5)
            FROM generate_series(1, CAST(:rows AS integer)) n
        """), args)
        await conn.exec_driver_sql("ANALYZE graph_search")
        s = GRAPH_SEARCH.c
        statement = _newest_lexical_scope(UNIT, GraphReadTime(AT), scope, (s.graph_id, s.text))
        observed = (await conn.scalars(statement)).all()
        expected = (await conn.scalars(sa.text("""
            SELECT graph_id FROM graph_search WHERE unit = :unit
            ORDER BY coalesce(occurred_at, asserted_at) DESC, graph_id LIMIT :budget
        """), {"unit": UNIT, "budget": LEXICAL_SCOPE_ROWS})).all()
        assert observed == expected
        plan = await _measure(conn, _sql(statement))
        visits, buffers, accesses = plan["rows"], plan["buffers"], plan["access"]
        time = GraphReadTime(AT, event_ceiling=AT,
                             seed_window=SeedWindow(AT - timedelta(days=7), AT))
        witness = _window_candidates(UNIT, time, scope, (), "common lexical text",
                                     _lexical_key_count(UNIT, time, scope))
        assert witness is not None
        statement = sa.select(witness)
        with _statement_count(scenario.engine) as statements:
            result = (await conn.execute(statement)).one()
        assert result.overflow and len(result.ids) == OUTSIDE_SEED_KEYS
        (sql, params), = statements
        explain = await _executed_plan(conn, sql, params)
        branch, = (node for node in _nodes(explain)
                   if node.get("Subplan Name") == "CTE outside_window_keys")
        outside_visits, outside_buffers, outside_scans = _plan_work(branch)
        assert outside_visits <= OUTSIDE_SEED_KEYS + len(rooms) + 2, branch
        assert branch["Actual Rows"] == OUTSIDE_SEED_KEYS + 1, branch
    # The extra key is the empty lineage bucket permitted by every audience.
    assert visits <= LEXICAL_SCOPE_ROWS + len(rooms) + 2, (visits, accesses)
    assert {index for _, index, loops in accesses if loops} == {
        "idx_graph_search_lexical_room_time",
    }
    record_property("lexical_many_room_work", {"rows": visits, "buffers": buffers,
                                               "accesses": accesses})
    record_property("outside_window_many_room_work", {"rows": outside_visits,
                    "buffers": outside_buffers, "accesses": outside_scans})
