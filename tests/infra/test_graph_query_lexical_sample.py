"""The newest lexical sample merges many room keys with bounded work."""
from datetime import timedelta

import sqlalchemy as sa

from nora.domain.clearance import for_nobody
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory import GraphReadTime
from nora.memory.adapters.query_engine_search import (
    OUTSIDE_SEED_KEYS,
    _lexical_key_count,
    _newest_lexical_scope,
    _window_candidates,
    lexical_ranks,
)
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, SeedWindow
from nora.memory.domain.retrieval import RetrievalScope
from tests.fixtures.graph_query_measurements import (
    _executed_plan,
    _nodes,
    _plan_work,
    _statement_count,
)
from tests.infra.test_graph_query_cost import _measure, _sql
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario


async def test_newest_lexical_sample_merges_room_keys_with_bounded_lookahead(scenario,
                                                                          record_property):
    rows = 32_768
    rooms = frozenset(f"room:{index}" for index in range(32))
    scope = RetrievalScope(UNIT, ROOM, False, frozenset(), frozenset(), None, {},
                           clearance=for_nobody(rooms))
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
                (graph_id, unit, text, table_name, exposure, lineage, occurred_at, asserted_at)
            SELECT 'merge-case:' || n, :unit, 'common lexical text', 'messages', 'internal',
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
        keys = _lexical_key_count(UNIT, time, scope)
        words = lexical_ranks(UNIT, time, scope, "common lexical text", scope=keys)
        witness = _window_candidates(UNIT, time, scope, (), words, keys)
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
