"""Parity for a deterministic audience subgraph from the pre-engine reader."""

import json
from dataclasses import replace
from pathlib import Path

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.test_retrieval_scope import AT, BOUNDS, PERSON, READ, claim_values, write_edge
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
    return readings


async def test_graph_query_audience_golden_parity(scenario):
    assert await _audience_readings(scenario) == json.loads(_EXPECTED.read_text())
