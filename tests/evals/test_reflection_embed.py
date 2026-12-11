"""The reflection replay embeds a wake's new search rows with the production worker."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.subject.reflection_sandbox import EmbedderDownError, embed_new_rows
from tests.infra.test_graph_search import MODEL_ID, _message, llama
from tests.infra.test_graph_search import engine as engine

pytestmark = pytest.mark.fresh_database

__all__ = ["engine", "llama"]


async def _vectors(engine) -> list[bool]:
    async with engine.connect() as conn:
        return [vector is not None for vector in await conn.scalars(
            sa.select(GRAPH_SEARCH.c.embedding))]


async def test_new_search_rows_get_vectors_from_the_production_worker(engine, llama):
    _, url = llama
    await _message(engine)
    assert not any(await _vectors(engine))

    await embed_new_rows(engine, url, MODEL_ID)

    assert all(await _vectors(engine)) and await _vectors(engine)


async def test_a_down_embedder_raises_and_leaves_the_rows_unembedded(engine):
    await _message(engine)

    with pytest.raises(EmbedderDownError, match="did not answer"):
        await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID)

    assert not any(await _vectors(engine))


async def test_nothing_owed_asks_the_embedder_nothing(engine):
    await embed_new_rows(engine, "http://127.0.0.1:9", MODEL_ID)  # no rows: no call, no outage
