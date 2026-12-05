"""Parity for a deterministic audience subgraph from the pre-engine reader."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM, FORGET_REQUEST, REGISTRY
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_store import SqlRetrieval, _EngineRetrieval
from nora.memory.domain.query_engine import GraphStop
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    PERSON,
    READ,
    UNIT,
    claim_values,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario
_EXPECTED = Path(__file__).parent.parent / "fixtures" / "graph-query-audience-golden.json"


def _public_result(result):
    return {
        "status": result.status,
        "limits": list(result.limits),
        "cause": result.cause,
        "new_count": result.new_count,
        "rows": [{
            "id": row.graph_id, "kind": row.kind, "basis": row.basis, "state": row.state,
            "distance": row.distance, "already_shown": row.already_shown,
            "edges": [[edge.type, edge.source, edge.target] for edge in row.edges],
            "evidence": [[handle.graph_id, handle.deleted_source] for handle in row.evidence],
            "content": row.content,
        } for row in result.rows],
    }


async def _seed_audience(scenario):
    await scenario.item("generated-message", "Synthetic observed evidence")
    await scenario.claim("generated-prior")
    await scenario.graph.revise(CLAIM, claim_values(
        "generated-revision", replaces="generated-prior", content={"text": "Synthetic revision"},
    ))
    await scenario.entity("generated-topic", name="Synthetic topic")
    await scenario.claim("generated-private", excluded_identities=[PERSON])
    await write_edge(scenario, "generated-revision", "generated-message", "cites")
    await write_edge(scenario, "generated-revision", "generated-topic", "about")
    await scenario.item("generated-dm", "Synthetic private evidence", room=DM, dm=True,
                        person=OTHER)
    await scenario.claim("generated-dm-claim", origin_room=f"signal:{DM}",
                         lineage=Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json())
    await write_edge(scenario, "generated-dm-claim", "generated-dm", "cites")
    await scenario.social("generated-opted-out", OTHER)
    await scenario.social("generated-opted-in", PERSON)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))


async def _audience_readings(scenario):
    service = scenario.service()
    readings = {}
    for label, anchors, bounds in (
        ("exact-revision", ("generated-prior", "generated-private"), BOUNDS),
        ("visible-evidence", ("generated-revision", "generated-private"),
         replace(BOUNDS, depth=0)),
    ):
        result = await service.retrieve(
            READ, RetrievalAnchors(graph_ids=anchors), bounds, now=AT,
            already_shown=frozenset({"generated-message"}),
        )
        readings[label] = _public_result(result)
    readings.update(await _scope_readings(scenario))
    return readings


async def _scope_readings(scenario):
    service = scenario.service()
    cases = (
        ("direct-room", ReadingRoom("signal", DM), ("generated-dm",), BOUNDS),
        ("shared-room", READ, ("generated-dm", "generated-dm-claim"), BOUNDS),
        ("social-opt-out", READ, ("generated-opted-out", "generated-opted-in"), BOUNDS),
        ("other-room-empty", READ, ("generated-dm", "generated-private"), BOUNDS),
        ("successor-outside-window", READ, ("generated-prior",),
         replace(BOUNDS, until=AT - timedelta(seconds=1))),
    )
    return {
        label: _public_result(await service.retrieve(room, RetrievalAnchors(ids), bounds, now=AT))
        for label, room, ids, bounds in cases
    }


async def test_graph_query_audience_golden_parity(scenario, record_property):
    await _seed_audience(scenario)
    result = await _audience_readings(scenario)
    record_property("graph_query_audience_golden", json.dumps(result))
    assert result == json.loads(_EXPECTED.read_text())
    with patch.object(SqlGraphRead, "reuse_retrieval_work", lambda _: None):
        assert result == await _audience_readings(scenario)


async def test_retrieval_reuse_is_admitted_and_dies_with_snapshot(scenario):
    item, retained, denied = "snapshot-item", "snapshot-retained", "snapshot-denied"
    await scenario.item(item)
    await scenario.claim(retained)
    await scenario.item(denied, excluded_identities=[PERSON])
    await write_edge(scenario, retained, item, "cites")
    await write_edge(scenario, retained, denied, "cites")
    reader = scenario.service()._reader
    assert isinstance(reader, SqlRetrieval)
    args = READ, frozenset(), None, BOUNDS, AT
    async with reader._engine.request_snapshot():
        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            first = graph._read
            assert await first._conn.get_isolation_level() == "REPEATABLE READ"
            assert await first._conn.scalar(sa.text("SHOW transaction_read_only")) == "on"
            snapshot = sa.select(sa.cast(sa.func.pg_current_snapshot(), sa.Text))
            held = await first._conn.scalar(snapshot)
            before = await graph.resolve_exact_seeds((item, retained, denied))
            assert before.ids == (item, retained)
            walk = await graph.walk_frontier((retained,), frozenset())
            assert walk[retained].ids == (item,)
            reuse = first._reuse
            assert reuse is not None and item in reuse.structure and denied not in reuse.structure
            assert f"edge:cites:{retained}:{denied}" not in reuse.structure
            assert reuse.edges((retained,), (), first._budget.rows) is not None

            async with scenario.engine.begin() as conn:
                await conn.execute(sa.insert(REGISTRY).values(id="snapshot-forget", unit=UNIT,
                                                              kind="item"))
                await conn.execute(sa.insert(FORGET_REQUEST).values(
                    graph_id="snapshot-forget", unit=UNIT, author=PERSON, targets=[item],
                    delete_now=False, asserted_at=AT,
                ))
            assert await first._conn.scalar(snapshot) == held
            assert [row.graph_id for row in (await first.open_rows((item,))).values] == [item]
        assert first._reuse is None

        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            assert graph._read._reuse is not reuse
            assert (await graph.resolve_exact_seeds((item, retained, denied))).ids == (retained,)
            assert (await graph.walk_frontier((retained,), frozenset()))[retained].ids == ()
            [row] = await graph.load({retained: 0}, frozenset())
            assert not row.evidence


async def test_retrieval_reuse_preserves_edge_caps_and_unavailable(scenario):
    root = "bounded-root"
    await scenario.claim(root)
    keys = tuple(f"bounded-item:{i:02d}" for i in range(33))
    for key in keys:
        await scenario.item(key)
        await write_edge(scenario, root, key, "cites")
    bounds = replace(BOUNDS, rows=2)
    reader = scenario.service()._reader
    args = READ, frozenset(), None, bounds, AT
    async with reader.open_retrieval(*args) as graph:
        assert isinstance(graph, _EngineRetrieval)
        read = graph._read
        reuse = read._reuse
        assert reuse is not None
        complete = await read.edge_batch((keys[0],))
        assert complete[0].status == "ok"
        assert reuse.edges((keys[0],), (), read._budget.rows) == complete
        bounded = await read.edge_batch((root,))
        assert bounded[0].stop == GraphStop("edges", "edges")
        assert reuse.edges((root,), (), read._budget.rows) is None
        assert (await read.edge_batch((root,))) == bounded
        read._deadline = 0
        expired_edge = await read.edge_batch((keys[0],))
        expired_structure = await read.open_rows((keys[0],), projection="structure")
        assert (expired_edge[0].status, expired_edge[0].cause) == (
            "unavailable", "statement_failed",
        )
        assert (expired_structure.status, expired_structure.cause) == (
            "unavailable", "statement_failed",
        )
    closed = await read.edge_batch((keys[0],))
    assert closed[0].status == "unavailable" and closed[0].cause == "snapshot_closed"

    with patch.object(SqlGraphRead, "reuse_retrieval_work", lambda _: None):
        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            uncached = graph._read
            assert await uncached.edge_batch((keys[0],)) == complete
            assert await uncached.edge_batch((root,)) == bounded
            uncached._deadline = 0
            assert await uncached.edge_batch((keys[0],)) == expired_edge
            assert await uncached.open_rows((keys[0],), projection="structure") == expired_structure
        assert await uncached.edge_batch((keys[0],)) == closed
