"""Local absolute-ceiling readback on a synthetic empty-lineage unit."""
import json
from asyncio import to_thread
from dataclasses import replace
from datetime import timedelta
from functools import partial

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.migrations_runner import prepare_graph_query_schema
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.testing.memory_index import FakeQueryEmbedder
from tests.fixtures.graph_query_called_oracle import check_seed_walk_budget
from tests.fixtures.graph_query_cases import request_cases_from_template
from tests.fixtures.graph_query_growth_pair import shift_search_messages
from tests.fixtures.graph_query_legacy import REQUEST_CEILINGS_MS
from tests.fixtures.graph_query_measurements import _p95, _request_work
from tests.fixtures.graph_query_seed_census import seed_census
from tests.fixtures.graph_query_vector_probe import (
    _remove_vector_index,
    fixture_vector_index_ddl,
    measure_retrieval_vector,
    request_database,
)
from tests.infra.test_retrieval_scope import READ, UNIT

_MODEL = "fixture-model"
_VECTOR = [1.0] + [0.0] * 2047
_QUERY = "An addressing message"


async def _normalize(db, embedded):
    definition = await _remove_vector_index(db)

    while True:
        async with db.begin() as conn:
            changed = await conn.execute(sa.text("""
                WITH batch AS (
                    SELECT id FROM messages
                    WHERE unit = :unit AND lineage IS DISTINCT FROM '{}'::jsonb
                    ORDER BY id LIMIT 1000
                )
                UPDATE messages SET lineage = '{}'::jsonb WHERE id IN (SELECT id FROM batch)
            """), {"unit": UNIT})
        if not changed.rowcount:
            break

    async with db.begin() as conn:
        await conn.execute(sa.text("""
            WITH selected AS MATERIALIZED (
                SELECT graph_id FROM graph_search
                 WHERE unit = :unit AND embedding IS NOT NULL
                 ORDER BY (graph_id = 'sender-claim') DESC, (table_name = 'messages') DESC, graph_id
                 LIMIT :embedded
            )
            UPDATE graph_search g SET
                embedding_model = CASE WHEN selected.graph_id IS NOT NULL THEN :model END,
                embedding = CASE WHEN selected.graph_id IS NOT NULL THEN old.embedding END
              FROM graph_search old LEFT JOIN selected USING (graph_id)
             WHERE old.unit = :unit AND old.embedding IS NOT NULL
               AND (old.unit, old.graph_id) = (g.unit, g.graph_id)
        """), {"unit": UNIT, "embedded": embedded, "model": _MODEL})
        await fixture_vector_index_ddl(conn, definition)
        count = (await conn.execute(sa.text("""
            SELECT count(embedding), count(embedding) FILTER (WHERE lineage_room = ''),
                   count(DISTINCT embedding_model) FILTER (WHERE embedding IS NOT NULL),
                   count(embedding) FILTER (WHERE table_name = 'messages')
              FROM graph_search WHERE unit = :unit
        """), {"unit": UNIT})).one()
    await to_thread(prepare_graph_query_schema, db.url.render_as_string(hide_password=False),
                    reader_indexes=True)
    assert tuple(count[:3]) == (embedded, embedded, 1), count
    return count[3]


async def measure_real_shape(
    scenario, template, embedded, record_property, *, in_window=False, preflight=False,
    linked_claim_control=False,
):
    async with request_database(scenario.engine, template) as db:
        world = replace(scenario, engine=db)
        messages = await _normalize(db, embedded)
        setup, requests = await request_cases_from_template(
            world, template.foreground, check_called_profiles=not in_window,
        )
        _, _, _, now = setup
        cases = {name: requests[name] for name in ("called", "debrief", "wake", "review")}
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        sql = SqlRetrieval(db, access, lineage, _MODEL)
        svc = RetrievalService(sql, FakeQueryEmbedder({_QUERY: _VECTOR}))
        bounds = declaration("called").bounds(now)
        shifted = None
        if in_window:
            async with db.connect() as conn:
                keys = tuple(await conn.scalars(sa.text("""
                    SELECT graph_id FROM graph_search
                    WHERE unit = :unit AND embedding_model = :model AND embedding IS NOT NULL
                      AND NOT (coalesce(occurred_at, asserted_at) BETWEEN :since AND :until)
                    ORDER BY graph_id
                """), {"unit": UNIT, "model": _MODEL, "since": bounds.since,
                       "until": bounds.until}))
            assert keys and all(key.startswith("unrelated-message:") for key in keys), keys[:10]
            shifted = await shift_search_messages(db, keys, now - timedelta(days=30))

        async def vector():
            async with sql.open_retrieval(READ, frozenset(), None, bounds, now) as read:
                candidates = await read.vector(_VECTOR)
            if not in_window or embedded == 7655:
                assert candidates.ids[0] == "sender-claim", candidates
            else:
                assert candidates.ids or candidates.cause == "vector_candidates", candidates

        async def lexical():
            async with sql.open_retrieval(READ, frozenset(), None, bounds, now) as read:
                candidates = await read.lexical(_QUERY)
            assert candidates.ids and candidates.cause in (None, "lexical_breadth"), candidates

        async def retrieve(check_expected=True):
            result = await svc.retrieve(
                READ, RetrievalAnchors(graph_ids=("measure-prior",), query=_QUERY), bounds, now=now,
            )
            assert result.status in ("ok", "partial")
            if check_expected:
                assert {"measure-head", "sender-claim"} <= {row.graph_id for row in result.rows}

        cases.update(vector_seed=vector, retrieval=retrieve)
        walks = {}
        if in_window:
            cases["lexical"] = lexical
            _, positive = await request_cases_from_template(world, template.foreground)
            reads = {"called": "room-claim", "retrieval": "measure-evidence"}
            cases["retrieval"] = partial(retrieve, False)
            positive["retrieval"] = retrieve
            for name, linked in reads.items():
                result, saturated = await check_seed_walk_budget(
                    db, cases[name], UNIT, _MODEL,
                    linked=linked if linked_claim_control else None,
                )
                ids = tuple(row.graph_id for row in result.rows)
                walks[name] = {
                    "saturated": saturated, "ids": ids, "status": result.status,
                    "limits": result.limits, "cause": result.cause,
                }
                if not saturated:
                    cases[name] = positive[name]
                    if linked_claim_control:
                        await cases[name]()
            if linked_claim_control:
                if embedded == 7655:
                    assert walks["called"]["saturated"], walks
                record_property("linked_claim_budget", json.dumps(walks))
        census = await seed_census(db, cases)
        expected_path = "approximate" if in_window and embedded == 9612 else "exact"
        [vector_scope] = census["vector_seed"]["seeds"]
        assert vector_scope["branch"] == expected_path, vector_scope
        if in_window:
            assert vector_scope["in_window_keys"] == embedded, vector_scope
        record_property("seed_scope_preflight", json.dumps({
            "fixture": template.receipt(), "derivation": shifted,
            "scope": census, "purpose": "absolute ceiling" if in_window else "window correctness",
            "walks": walks,
        }, default=str))
        assert not {name: row["failed"] for name, row in census.items() if row["failed"]}, census
        if preflight:
            return
        p95 = await _p95(cases, more_samples=frozenset(cases))
        full = await _request_work(db, cases)
        ceilings = {**REQUEST_CEILINGS_MS, "vector_seed": 200}
        receipt = {}
        for name, metrics in full.items():
            plans = metrics["plans"]
            vector_calls = sum("vector_scope_count" in plan["statement"] for plan in plans)
            graph_scans = [(kind, index) for plan in plans
                           for relation, kind, index in plan["executed_access"]
                           if relation == "graph_search"]
            ann = any(index == "idx_graph_search_embedding_256" for _, index in graph_scans)
            receipt[name] = {
                "p95_ms": p95[name], "ceiling_ms": ceilings[name],
                "statements": metrics["statements"], "rows": metrics["rows"],
                "buffers": metrics["buffers"], "vector_seeds": vector_calls,
                "path": "approximate" if ann else "exact" if vector_calls else "queryless",
                "graph_search_access": graph_scans,
                "temp_blocks": sum(plan["temp_read"] + plan["temp_written"] for plan in plans),
            }
        record_property("real_shape_paths", json.dumps({
            "embedded": embedded, "empty_key": embedded, "messages": messages,
            "fixture": template.receipt(), "reads": receipt,
            "vector_plan": await measure_retrieval_vector(db, sql, _VECTOR, bounds),
        }))
        print(json.dumps(receipt), flush=True)
        assert all(row["temp_blocks"] == 0 and row["p95_ms"] <= row["ceiling_ms"]
                   for row in receipt.values()), receipt
        assert receipt["vector_seed"]["path"] == expected_path
        assert receipt["called"]["statements"] <= 20
        assert receipt["debrief"]["statements"] <= 10
