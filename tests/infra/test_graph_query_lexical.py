"""Bounded lexical seeds agree with an exact admitted-scope oracle."""
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.adapters.query_engine_search import _newest_lexical_scope
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS
from nora.memory.domain.retrieval import RetrievalScope
from nora.memory.wire import graph_query_engine
from tests.infra.test_graph_query_cost import _measure, _sql
from tests.infra.test_retrieval_scope import AT, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

QUERY = "zebra quartz harmonica needle"
BUDGET = GraphReadBudget(20, 40, 4, 20, 1, 10)


async def _fill(scenario, count):
    async with scenario.engine.begin() as conn:
        for first in range(1, count + 1, 300):
            params = {"unit": UNIT, "room": ROOM, "first": first,
                      "last": min(first + 299, count), "at": AT - timedelta(days=2)}
            await conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind, table_name)
                SELECT 'unmatched-' || n, :unit, 'item', 'messages'
                FROM generate_series(CAST(:first AS int), CAST(:last AS int)) n
            """), params)
            await conn.execute(sa.text("""
                INSERT INTO messages (
                    platform, sender_id, conversation_id, conversation_type, body,
                    ts, unit, graph_id, origin_room, occurred_at
                ) SELECT 'signal', 'synthetic-r1-' || n, :room, 'group',
                         'ordinary synthetic filler note',
                         (extract(epoch FROM CAST(:at AS timestamptz))*1000)::bigint + n,
                         :unit, 'unmatched-' || n, :room, :at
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
            await scenario.item(f"common-{i}", QUERY + f" followup {i}",
                                at=AT - timedelta(hours=9))
    if case == "denied":
        # The SQL pushdown permits empty lineage, but full admission rejects
        # this other room's raw DM item despite its higher trigram score.
        await scenario.item("denied", QUERY, at=AT - timedelta(days=5), dm=True,
                            room="denied-direct-room")
    if case == "just-over":
        await scenario.item("too-old", QUERY, at=AT - timedelta(days=5))
    if case != "none":
        body = QUERY + " update" if case in ("denied", "just-over") else QUERY
        stamp = AT - (timedelta(days=3) if case == "oldest" else timedelta(minutes=1))
        await scenario.item("admitted", body, at=stamp)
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
    assert footprint[0] == footprint[1] and footprint[0] > BUDGET.candidates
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
        assert result.stop is not None and result.stop.bound == "lexical_breadth"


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
                (graph_id, unit, text, table_name, lineage, occurred_at, asserted_at)
            SELECT 'merge-case:' || n, :unit, 'common lexical text', 'messages',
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
        visits, buffers, accesses = await _measure(conn, _sql(statement))
    # The extra key is the empty lineage bucket permitted by every audience.
    assert visits <= LEXICAL_SCOPE_ROWS + len(rooms) + 2, (visits, accesses)
    assert {index for _, index, loops in accesses if loops} == {
        "idx_graph_search_lexical_room_time",
    }
    record_property("lexical_many_room_work", {"rows": visits, "buffers": buffers,
                                               "accesses": accesses})
