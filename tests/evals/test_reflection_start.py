"""The sandbox starts without the source's prior inferred rows, and the source stays as it was."""

import hashlib
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from evals.reflection_replay import clear_prior_inferred
from nora.infra.sql import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    ENTITY,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.memory.adapters.claim_support import SqlClaimSupport
from tests.infra.test_cognitive_graph_admission import (
    CLAIM_PROPOSAL,
    PASS,
    TOPIC,
    _about,
    _service,
)
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.integration.eval_clone_support import _eval_database

pytestmark = pytest.mark.fresh_database

_TABLES = (REGISTRY, ENTITY, CLAIM, EDGE, CLAIM_SUPPORT, GRAPH_STIMULUS, GRAPH_SEARCH)


async def _counts(url: str) -> dict[str, int]:
    reader = create_readonly_sql_engine(url)
    try:
        async with reader.connect() as conn:
            return {table.name: await conn.scalar(
                sa.select(sa.func.count()).select_from(table).where(table.c.unit == "u"))
                for table in _TABLES}
    finally:
        await reader.dispose()


async def _digest(url: str) -> str:
    reader = create_readonly_sql_engine(url)
    try:
        async with reader.connect() as conn:
            rows = [tuple(row) for row in await conn.execute(sa.text(
                "SELECT 'registry', id FROM registry UNION ALL SELECT 'search', graph_id "
                "FROM graph_search UNION ALL SELECT 'edge', id FROM edge ORDER BY 1, 2"))]
        return hashlib.sha256(repr(rows).encode()).hexdigest()
    finally:
        await reader.dispose()


async def _seed(engine) -> None:
    """A computed person who stays, and a prior topic, claim, edges, tally and stimulus."""
    await _service(engine).admit(
        (TOPIC, replace(CLAIM_PROPOSAL, part="trait",
                        links=(_about(CLAIM_PROPOSAL.id, TOPIC.id),))),
        PASS, ("item-1",))
    await SqlClaimSupport(engine, SqlCognitiveGraph(engine)).rebuild(
        unit="u", claim_id=CLAIM_PROPOSAL.id, at=datetime(2026, 10, 1, tzinfo=UTC))
    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS).values(
            unit="u", kind="verdict", graph_id=CLAIM_PROPOSAL.id,
            eligible_at=datetime(2026, 10, 1, tzinfo=UTC), source="claim"))
        await conn.execute(sa.insert(REGISTRY).values(id="person", unit="u", kind="entity"))
        await conn.execute(sa.insert(ENTITY).values(
            id="person", unit="u", kind="entity", basis="computed", state="admitted",
            writer="fixture", exposure="internal", name="Fixture person"))


async def test_reflection_clears_prior_inferred_rows_and_leaves_source(
    engine, clean_pg_url, pg_admin,
):
    await _seed(engine)
    await engine.dispose()
    source = make_url(clean_pg_url).database
    seeded, digest = await _counts(clean_pg_url), await _digest(clean_pg_url)

    with _eval_database(pg_admin, source, f"clone_{uuid.uuid4().hex}") as clone:
        sandbox = create_sql_engine(clone)
        try:
            async with sandbox.begin() as conn:
                cleared = await clear_prior_inferred(conn, "u", source_database=source)
            after = await _counts(clone)
        finally:
            await sandbox.dispose()

    assert cleared == {"entities": 1, "claims": 1, "edges": 2, "stimuli": 1, "derived_rows": 1,
                       "search_rows": 2, "registry_entries": 5}
    assert after == {"registry": 2, "entity": 1, "claim": 0, "edge": 0, "claim_support": 0,
                     "graph_stimulus": 0, "graph_search": 1}  # the computed person and item stay
    assert (await _counts(clean_pg_url), await _digest(clean_pg_url)) == (seeded, digest)


async def test_the_source_database_is_never_cleared(engine, clean_pg_url):
    await _seed(engine)
    source = make_url(clean_pg_url).database

    async with engine.begin() as conn:
        with pytest.raises(ValueError, match="never cleared"):
            await clear_prior_inferred(conn, "u", source_database=source)
    assert (await _counts(clean_pg_url))["claim"] == 1
