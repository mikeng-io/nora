"""The retrieval service reports when seeds spend the row budget before the walk."""

from dataclasses import replace
from datetime import timedelta

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory import wire
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalBounds
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.infra.test_graph_query_seed_window import _items
from tests.infra.test_retrieval_scope import AT, READ, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

MODEL = "seed-budget-parity"
QUERY = "synthetic calculus datum"
VECTOR = [1.0, *([0.0] * 2047)]
ANCHORS = RetrievalAnchors(graph_ids=("budget-entity",), query=QUERY)
BOUNDS = RetrievalBounds(2, 8, 40, AT - timedelta(days=1), AT + timedelta(days=1))


async def seed_budget_case(scenario):
    await scenario.entity("budget-entity")
    await scenario.claim("walk-only-claim", content={"text": "Generated room profile fact"})
    await write_edge(scenario, "walk-only-claim", "budget-entity", "about")
    keys = tuple(f"candidate-{index:02d}" for index in range(45))
    await _items(scenario, keys, AT, body="Generated distant transcript")
    search = GRAPH_SEARCH.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            search.unit == UNIT, search.graph_id == sa.bindparam("fixture_key"),
        ).values(embedding=sa.bindparam("fixture_vector"), embedding_model=MODEL), [
            {"fixture_key": key, "fixture_vector": [-1.0, 0.05 + index / 100, *([0.0] * 2046)]}
            for index, key in enumerate(keys)
        ])


async def read_seed_budget_case(scenario, bounds=BOUNDS):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    reader = wire.retrieval(
        scenario.engine, access, lineage, FakeQueryEmbedder({QUERY: VECTOR}), MODEL,
    )
    return await reader.retrieve(READ, ANCHORS, bounds, now=AT)


async def test_seeds_exhausting_the_row_budget_disclose_a_partial_walk(scenario):
    await seed_budget_case(scenario)
    result = await read_seed_budget_case(scenario)
    assert result.status == "partial" and "rows" in result.limits, result
    assert len(result.rows) == BOUNDS.rows
    assert "walk-only-claim" not in {row.graph_id for row in result.rows}
    spacious = await read_seed_budget_case(scenario, replace(BOUNDS, rows=50))
    assert "walk-only-claim" in {row.graph_id for row in spacious.rows}, spacious
