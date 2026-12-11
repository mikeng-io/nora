"""A wake's new search rows are embedded by the production worker, then read back as complete."""

import pytest
import sqlalchemy as sa

from nora.infra.embedder import EmbedderRejectedError, LlamaEmbedder
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.subject.reflection_sandbox import (
    EmbedderDownError,
    EmbedIncompleteError,
    embed_new_rows,
)
from tests.infra.test_graph_search import MODEL_ID, _claim, llama
from tests.infra.test_graph_search import engine as engine

pytestmark = pytest.mark.fresh_database

__all__ = ["engine", "llama"]


async def _vectors(engine) -> list[bool]:
    async with engine.connect() as conn:
        return [vector is not None for vector in await conn.scalars(
            sa.select(GRAPH_SEARCH.c.embedding).where(GRAPH_SEARCH.c.graph_id.like("claim-%")))]


async def _write(engine, *texts: str) -> None:
    for number, text in enumerate(texts):
        await SqlCognitiveGraph(engine).create(CLAIM, _claim(f"claim-{number}", text))


async def test_new_search_rows_get_vectors_from_the_production_worker(engine, llama):
    _, url = llama
    await _write(engine, "Lanternclaim")
    assert not any(await _vectors(engine))

    await embed_new_rows(engine, url, MODEL_ID)

    assert await _vectors(engine) == [True]


async def test_a_down_embedder_raises_and_leaves_the_rows_unembedded(engine):
    await _write(engine, "Lanternclaim")

    with pytest.raises(EmbedderDownError, match="did not answer"):
        await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID)

    assert not any(await _vectors(engine))


async def test_a_row_the_embedder_refuses_is_counted_by_the_drain(engine, llama, monkeypatch):
    _, url = llama
    await _write(engine, "Lanternclaim", "Rejectme")
    original = LlamaEmbedder.embed_document

    async def embed_document(self, text):
        if "Rejectme" in text:
            raise EmbedderRejectedError("generated: this input")
        return await original(self, text)

    monkeypatch.setattr(LlamaEmbedder, "embed_document", embed_document)

    with pytest.raises(EmbedIncompleteError, match="failed 1 search rows"):
        await embed_new_rows(engine, url, MODEL_ID)

    assert sorted(await _vectors(engine)) == [False, True]


async def test_nothing_owed_asks_the_embedder_nothing(engine):
    await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID)


async def test_an_outage_failed_row_is_retried_by_a_resume_drain_not_skipped(engine, llama):
    fake, url = llama
    await _write(engine, "Lanternclaim")
    fake.status, fake.healthy = 503, False  # an outage that reaches the row
    with pytest.raises(EmbedderDownError, match="went unavailable"):
        await embed_new_rows(engine, url, MODEL_ID)
    fake.status, fake.healthy = 200, True

    await embed_new_rows(engine, url, MODEL_ID)  # backed off for a minute: nothing is due
    assert not any(await _vectors(engine))  # a plain drain skips it silently

    await embed_new_rows(engine, url, MODEL_ID, after_outage=True)

    assert await _vectors(engine) == [True]
