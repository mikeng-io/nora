"""Parity for a deterministic audience subgraph from the pre-engine reader."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    PERSON,
    READ,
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


async def _audience_readings(scenario):
    await scenario.item("generated-message", "Synthetic observed evidence")
    await scenario.claim("generated-prior")
    await scenario.graph.revise(CLAIM, claim_values(
        "generated-revision", replaces="generated-prior", content={"text": "Synthetic revision"},
    ))
    await scenario.entity("generated-topic", name="Synthetic topic")
    await scenario.claim("generated-private", excluded_identities=[PERSON])
    await write_edge(scenario, "generated-revision", "generated-message", "cites")
    await write_edge(scenario, "generated-revision", "generated-topic", "about")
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
    await scenario.item("generated-dm", "Synthetic private evidence", room=DM, dm=True,
                        person=OTHER)
    await scenario.claim("generated-dm-claim", origin_room=f"signal:{DM}",
                         lineage=Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json())
    await write_edge(scenario, "generated-dm-claim", "generated-dm", "cites")
    await scenario.social("generated-opted-out", OTHER)
    await scenario.social("generated-opted-in", PERSON)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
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
    result = await _audience_readings(scenario)
    record_property("graph_query_audience_golden", json.dumps(result))
    assert result == json.loads(_EXPECTED.read_text())
