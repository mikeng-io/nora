"""A wake's new search rows are embedded by the production worker, then read back as complete."""

import pytest
import sqlalchemy as sa

from nora.infra.embedder import EmbedderRejectedError
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.subject import sandbox_index
from nora.subject.reflection_sandbox import (
    EmbedderDownError,
    EmbedIncompleteError,
    embed_new_rows,
)
from tests.infra.test_graph_search import _UNIT, MODEL_ID, _claim, llama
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

    await embed_new_rows(engine, url, MODEL_ID, _UNIT)

    assert await _vectors(engine) == [True]


async def test_a_down_embedder_raises_and_leaves_the_rows_unembedded(engine):
    await _write(engine, "Lanternclaim")

    with pytest.raises(EmbedderDownError, match="did not answer"):
        await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID, _UNIT)

    assert not any(await _vectors(engine))


async def test_a_row_the_worker_gave_up_on_is_read_back_as_owed(engine, llama, monkeypatch):
    _, url = llama
    await _write(engine, "Lanternclaim", "Rejectme")
    original = sandbox_index._WatchedEmbedder.embed_document

    async def embed_document(self, text):
        if "Rejectme" in text:
            raise EmbedderRejectedError("generated: this input")
        return await original(self, text)

    monkeypatch.setattr(sandbox_index._WatchedEmbedder, "embed_document", embed_document)

    with pytest.raises(EmbedIncompleteError, match="1 search rows"):
        await embed_new_rows(engine, url, MODEL_ID, _UNIT)

    assert sorted(await _vectors(engine)) == [False, True]


async def test_nothing_owed_asks_the_embedder_nothing(engine):
    await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID, _UNIT)
