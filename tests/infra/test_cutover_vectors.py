"""The settle takes the finished copy's search vectors where model and input are the same."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves the imported fixtures.
import pytest
import sqlalchemy as sa

from nora.infra.embedder import fingerprint
from nora.infra.sql.cognitive_graph_schema import (
    EMBEDDING_DIMENSIONS,
    FORGET_REQUEST,
    GRAPH_CLAIM_REVOCATION,
    GRAPH_SEARCH,
    MEDIA_ITEM,
)
from nora.memory.adapters import cutover_vectors
from nora.memory.adapters.cutover_vectors import VectorSource, copy_vectors
from tests.infra.cutover_import_fixtures import UNIT_A, UNIT_B, cutover_dbs  # noqa: F401 — fixture
from tests.infra.test_cutover_command import LATE, window  # noqa: F401 — fixture

pytestmark = pytest.mark.asyncio
SEARCH = GRAPH_SEARCH.c
_VECTOR = sa.text(
    "(SELECT array_agg(('x' || substr(md5(graph_search.graph_id || n), 1, 6))::bit(24)::int"
    " / 16777216.0)::real[]::halfvec FROM generate_series(1, :dimensions) n)",
).bindparams(dimensions=EMBEDDING_DIMENSIONS)


@pytest.fixture
async def embedded(window, cutover_dbs):
    """The finished copy with every search row embedded, as the worker leaves it."""
    finished, _result, ids = cutover_dbs
    model = fingerprint(window.cfg.memory.index.embedder_model)
    async with finished.begin() as conn:
        # The post is in search only once nobody asks to forget it.
        await conn.execute(sa.update(FORGET_REQUEST).values(targets=[ids.claim_tombstoned]))
        await conn.execute(sa.text(
            "SELECT nora_graph_search_refresh(:unit, :post, 'social_item')",
        ), {"unit": UNIT_B, "post": ids.social_item_src})
        await conn.execute(sa.update(GRAPH_SEARCH).values(
            embedding=_VECTOR, embedding_model=model, embedded_at=1234, embed_input=sa.case(
                (SEARCH.table_name == "media_item", "bytes"), else_="text"),
        ))
    return window, ids


async def _settle(window):
    assert (await window.run("import")).ok
    settled = await window.run("settle", due={str(LATE): "send"})
    assert settled.ok, settled
    return settled.counts["vectors"]


async def _vectors(engine) -> dict[str, tuple]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(
            SEARCH.graph_id, sa.cast(SEARCH.embedding, sa.Text), SEARCH.embedding_model,
            SEARCH.embedded_at, SEARCH.embed_input,
        ).where(SEARCH.embedding.is_not(None)))
        return {row[0]: tuple(row[1:]) for row in rows}


async def test_the_same_model_and_input_keep_their_vector_under_the_result_id(
    embedded, monkeypatch,
) -> None:
    window, ids = embedded
    monkeypatch.setattr(cutover_vectors, "_PAGE", 2)
    async with window.finished.begin() as conn:
        # A picture's vector is of its file: another reading of the same file keeps it.
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            SEARCH.graph_id == ids.media_gid).values(text="another reading"))
    counts = await _settle(window)

    before, after = await _vectors(window.finished), await _vectors(window.result)
    assert after[ids.claim_rev] == before[ids.claim_rev]
    assert after[ids.media_gid] == before[ids.media_gid]
    assert after[ids.social_item_tgt] == before[ids.social_item_src]
    assert counts["copied"] == len(after)
    async with window.result.connect() as conn:
        assert sum(counts.values()) == await conn.scalar(
            sa.select(sa.func.count()).select_from(GRAPH_SEARCH))


async def test_another_model_or_input_gets_no_vector(embedded) -> None:
    window, ids = embedded
    left = {
        ids.claim_rev: {"embedding_model": "another-model"},
        ids.exchange_gid: {"text": "Generated words from before an edit"},
        ids.topic_id: {"embedding": None, "embedding_model": None},
    }
    async with window.finished.begin() as conn:
        for graph_id, values in left.items():
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                SEARCH.graph_id == graph_id).values(**values))
        await conn.execute(sa.update(MEDIA_ITEM).where(
            MEDIA_ITEM.c.graph_id == ids.media_gid).values(sha256="e" * 64))
    counts = await _settle(window)

    after = await _vectors(window.result)
    assert not {*left, ids.media_gid} & after.keys()
    # The open intention names the post, whose id is another one in the result.
    assert (counts["other_model"], counts["other_input"], counts["no_vector"]) == (1, 3, 1)
    assert counts["copied"] == len(after) > 0
    assert counts["not_in_finished_copy"] >= 2, "the reminders are new"


async def test_a_withdrawn_row_gets_no_vector(embedded) -> None:
    window, ids = embedded
    await _settle(window)
    async with window.result.begin() as conn:
        await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
        await conn.execute(sa.update(GRAPH_SEARCH).values(embedding=None, embedding_model=None))
        await conn.execute(sa.insert(GRAPH_CLAIM_REVOCATION).values(
            unit=UNIT_A, graph_id=ids.claim_rev))
    counts = await copy_vectors(window.result, VectorSource(
        window.finished, fingerprint(window.cfg.memory.index.embedder_model)))
    assert counts["withdrawn"] == 1
    assert ids.claim_rev not in await _vectors(window.result)
