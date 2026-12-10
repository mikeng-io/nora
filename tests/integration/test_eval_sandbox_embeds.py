"""An eval sandbox embeds what its source cannot supply, gated on its own rows per kind.

A down embedder refuses the draw; a reuse calls no embedder; adoption still wins; a media
item custody cannot supply stays unembedded, counted. Real databases and a fake
llama-server for the host embedder; every row is synthetic.
"""

from __future__ import annotations

import hashlib
from contextlib import AsyncExitStack
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestServer
from sqlalchemy.engine import make_url

from nora.infra.embedder import model_file
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.engine import create_sql_engine
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_index import (
    COVERAGE_FLOOR,
    Coverage,
    GraphIndexRefusedError,
    IndexCache,
    index_sandbox,
    refuse_low_coverage,
)
from tests.infra.test_graph_search import MODEL, MODEL_ID
from tests.infra.test_graph_search import llama as graph_llama
from tests.infra.test_item_registration import _registration, _Writer
from tests.infra.test_media_item_search import _append_visual
from tests.integration.test_eval_sandbox_vectors import _embed, _write
from tests.unit.test_embedder import FakeLlamaServer

llama = graph_llama

CLAIMS = {
    "c-dinner": "dinner on friday at the noodle place",
    "c-game": "bring the board game",
}


async def _seeded(stack: AsyncExitStack, source_url: str, template: str) -> tuple[str, Any]:
    """A sandbox holding exchange and entity rows from a registered message, and claims."""
    url = await stack.enter_async_context(sandbox_database(source_url, template=template))
    engine = create_sql_engine(url)
    stack.push_async_callback(engine.dispose)
    await _Writer(engine, _registration()).write("messages")
    await _write(engine, CLAIMS)
    return url, engine


async def _moment(stack: AsyncExitStack, source_url: str, template: str) -> str:
    """One seeded snapshot, by database name, that draws are cloned from."""
    url = await stack.enter_async_context(sandbox_database(source_url, template=template))
    engine = create_sql_engine(url)
    try:
        await _Writer(engine, _registration()).write("messages")
        await _write(engine, CLAIMS)
    finally:
        await engine.dispose()
    return str(make_url(url).database)


async def _draw(stack: AsyncExitStack, source_url: str, moment: str) -> tuple[str, Any]:
    url = await stack.enter_async_context(sandbox_database(source_url, template=moment))
    engine = create_sql_engine(url)
    stack.push_async_callback(engine.dispose)
    return url, engine


async def _kinds(engine: Any) -> dict[str, tuple[int, int]]:
    """Per `table_name`: rows, and rows holding a vector of `MODEL`."""
    row = GRAPH_SEARCH.c
    async with engine.connect() as conn:
        result = await conn.execute(sa.select(
            row.table_name, sa.func.count(),
            sa.func.count().filter(row.embedding_model == MODEL),
        ).group_by(row.table_name))
    return {str(name): (int(total), int(held)) for name, total, held in result}


async def test_rows_the_source_cannot_supply_are_embedded_and_pass_the_gate(
    clean_pg_url, pg_template, llama,
):
    fake, url = llama
    async with AsyncExitStack() as stack:
        sandbox = await _seeded(stack, clean_pg_url, pg_template)
        built = await index_sandbox(
            sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, embedder_url=url,
        )
        kinds = await _kinds(sandbox[1])

    assert {"graph_exchange", "entity", "claim"} <= kinds.keys(), kinds  # positive control
    assert all(total == held for total, held in kinds.values()), kinds
    assert built.coverage.owed == 0 and built.coverage.embedded == sum(
        total for total, _ in kinds.values())
    assert built.embedded_here == built.coverage.embedded and fake.calls >= built.embedded_here
    assert built.source.embedded == 0  # the source supplied nothing
    assert "graph_exchange " in built.line() and "entity " in built.line()


async def test_a_down_embedder_refuses_the_draw_and_keeps_nothing(
    clean_pg_url, pg_template, unused_tcp_port,
):
    cache = IndexCache()
    async with AsyncExitStack() as stack:
        sandbox = await _seeded(stack, clean_pg_url, pg_template)
        with pytest.raises(GraphIndexRefusedError, match="did not answer /props"):
            await index_sandbox(
                sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
                model_id=MODEL_ID, embedder_url=f"http://127.0.0.1:{unused_tcp_port}",
                cache=cache,
            )
        kinds = await _kinds(sandbox[1])

    assert not cache._entries
    assert sum(total for total, _ in kinds.values()) > 0  # positive control: rows are owed
    assert all(held == 0 for _, held in kinds.values()), kinds


async def test_an_embedder_failing_mid_index_refuses_the_draw(clean_pg_url, pg_template, llama):
    fake, url = llama
    fake.status = 503
    fake.healthy = False
    async with AsyncExitStack() as stack:
        sandbox = await _seeded(stack, clean_pg_url, pg_template)
        with pytest.raises(GraphIndexRefusedError, match="went unavailable while indexing"):
            await index_sandbox(
                sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
                model_id=MODEL_ID, embedder_url=url,
            )
        row = GRAPH_SEARCH.c
        async with sandbox[1].connect() as conn:
            errors = set(await conn.scalars(sa.select(row.embed_error).where(
                row.embed_error.isnot(None),
            )))
    assert fake.props_calls >= 1  # positive control: the embedder answered /props
    assert errors and all(error.startswith("unavailable:") for error in errors), errors


async def test_a_second_draw_reuses_the_image_without_calling_the_embedder(
    clean_pg_url, pg_template, llama,
):
    fake, url = llama
    cache = IndexCache()
    async with AsyncExitStack() as stack:
        moment = await _moment(stack, clean_pg_url, pg_template)
        first = await _draw(stack, clean_pg_url, moment)
        second = await _draw(stack, clean_pg_url, moment)
        a = await index_sandbox(
            first[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, embedder_url=url, cache=cache,
        )
        calls = (fake.calls, fake.props_calls)
        b = await index_sandbox(
            second[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, embedder_url=url, cache=cache,
        )
        assert await _kinds(second[1]) == await _kinds(first[1])

    assert a.embedded_here > 0 and calls[0] >= a.embedded_here  # positive control
    assert b.reused and b.embedded_here == 0
    assert (fake.calls, fake.props_calls) == calls
    assert b.coverage == a.coverage


async def test_adoption_wins_over_embedding_for_an_identical_input(
    clean_pg_url, pg_template, llama,
):
    fake, url = llama
    source = create_sql_engine(clean_pg_url)
    try:
        await _write(source, {"s-dinner": CLAIMS["c-dinner"]})
        await _embed(source, {CLAIMS["c-dinner"]: ("vector", (MODEL, 7))})
    finally:
        await source.dispose()
    async with AsyncExitStack() as stack:
        sandbox = await _seeded(stack, clean_pg_url, pg_template)
        built = await index_sandbox(
            sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, embedder_url=url,
        )
        row = GRAPH_SEARCH.c
        async with sandbox[1].connect() as conn:
            adopted = (await conn.execute(sa.select(
                sa.cast(row.embedding, sa.Text), row.embedded_at,
            ).where(row.text == CLAIMS["c-dinner"]))).one()

    assert [float(x) for x in adopted[0].strip("[]").split(",")].index(1.0) == 7
    assert adopted[1] == 1  # the source's worker state, not this pass's clock
    sent = [str(item.get("prompt_string")) for item in fake.accepted]
    assert not any(CLAIMS["c-dinner"] in prompt for prompt in sent)
    assert any(CLAIMS["c-game"] in prompt for prompt in sent)  # positive control
    assert built.coverage.owed == 0 and built.embedded_here == built.coverage.embedded - 1


async def test_a_media_item_without_custody_stays_unembedded_and_is_named(
    clean_pg_url, pg_template, llama,
):
    _, url = llama
    async with AsyncExitStack() as stack:
        sandbox = await _seeded(stack, clean_pg_url, pg_template)
        await _append_visual(
            sandbox[1], _registration(), sha256=hashlib.sha256(b"generated").hexdigest(),
        )
        built = await index_sandbox(
            sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
            model_id=MODEL_ID, embedder_url=url,
        )
        row = GRAPH_SEARCH.c
        async with sandbox[1].connect() as conn:
            media = (await conn.execute(sa.select(
                row.embedding, row.embed_attempts, row.embed_error, row.embed_input,
            ).where(row.table_name == "media_item"))).one()

    assert media == (None, 1, "unavailable:media custody unavailable", "bytes")
    kinds = dict(built.kinds)
    assert kinds["media_item"] == Coverage(embedded=0, owed=0, given_up=0, unreachable=1)
    assert kinds["graph_exchange"].embedded > 0 and kinds["graph_exchange"].owed == 0
    assert "short of input: media_item" in built.line()


def test_each_kind_is_gated_on_its_own_rows():
    passing = Coverage(embedded=19, owed=1, given_up=0)
    given_up = Coverage(embedded=19, owed=0, given_up=3)
    failing = Coverage(embedded=18, owed=2, given_up=0)
    unreachable = Coverage(embedded=0, owed=0, given_up=0, unreachable=327)
    refuse_low_coverage({"graph_exchange": passing, "media_item": unreachable})
    with pytest.raises(GraphIndexRefusedError, match="entity: 18 with a vector, 2 owed"):
        refuse_low_coverage({"graph_exchange": passing, "entity": failing})
    # A row the worker gave up on is still a row the sandbox could supply.
    with pytest.raises(GraphIndexRefusedError, match=r"claim: 19 with a vector, 0 owed \(3 given"):
        refuse_low_coverage({"graph_exchange": passing, "claim": given_up})
    assert COVERAGE_FLOOR == 0.95


class _FailsAfterFirst(FakeLlamaServer):
    """Answers the first `/embedding`, then is down: a partial outage mid-pass."""

    async def _embedding(self, request):
        if self.calls >= 1:
            self.status, self.healthy = 503, False
        return await super()._embedding(request)


@pytest.fixture
async def flaky():
    fake = _FailsAfterFirst()
    fake.model_path = f"/models/{model_file(MODEL_ID)}"
    server = TestServer(fake.app())
    await server.start_server()
    try:
        yield fake, str(server.make_url("")).rstrip("/")
    finally:
        await server.close()


async def test_a_partial_outage_refuses_though_adopted_media_rows_are_unreachable(
    clean_pg_url, pg_template, flaky,
):
    """Adopted custody misses, not retried this pass, never offset a text-row outage."""
    fake, url = flaky
    shas = [hashlib.sha256(f"generated-{n}".encode()).hexdigest() for n in range(6)]
    source = create_sql_engine(clean_pg_url)
    try:
        for sha in shas:
            await _append_visual(source, _registration(), sha256=sha)
        async with source.begin() as conn:
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.table_name == "media_item",
            ).values(embedded_at=sa.func.cast(9_000_000_000_000, sa.BigInteger),
                     embed_attempts=2, embed_input="bytes",
                     embed_error="unavailable:media custody unavailable"))
    finally:
        await source.dispose()
    async with AsyncExitStack() as stack:
        url_, engine = await _seeded(stack, clean_pg_url, pg_template)
        for sha in shas:
            await _append_visual(engine, _registration(), sha256=sha)
        with pytest.raises(GraphIndexRefusedError, match="went unavailable while indexing"):
            await index_sandbox(
                url_, source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
                model_id=MODEL_ID, embedder_url=url,
            )
        row = GRAPH_SEARCH.c
        async with engine.connect() as conn:
            adopted = await conn.scalar(sa.select(sa.func.count()).where(
                row.table_name == "media_item", row.embed_attempts == 2))
    assert adopted == len(shas)  # positive control: the misses were adopted, not retried
    assert fake.calls >= 2  # one embedding answered, then the outage


class _DownAfterTheCheck(FakeLlamaServer):
    """Answers the served-model check, then is down when the worker prepares."""

    async def _props(self, request):
        if self.props_calls >= 1:
            self.props_calls += 1
            self.healthy = False
            return self._error("generated outage", 503)
        return await super()._props(request)


async def test_an_outage_before_the_worker_prepares_refuses_the_draw(clean_pg_url, pg_template):
    fake = _DownAfterTheCheck()
    fake.model_path = f"/models/{model_file(MODEL_ID)}"
    server = TestServer(fake.app())
    await server.start_server()
    try:
        async with AsyncExitStack() as stack:
            sandbox = await _seeded(stack, clean_pg_url, pg_template)
            with pytest.raises(GraphIndexRefusedError, match="went unavailable while indexing"):
                await index_sandbox(
                    sandbox[0], source_url=clean_pg_url, revocation_authority_url=clean_pg_url,
                    model_id=MODEL_ID, embedder_url=str(server.make_url("")).rstrip("/"),
                )
    finally:
        await server.close()
    assert fake.props_calls == 2  # positive control: the check passed, preparation did not
    assert fake.calls == 0
