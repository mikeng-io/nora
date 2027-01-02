"""Search projection and downstream text custody for live graph writes."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace

import sqlalchemy as sa

from nora.infra.sql import graph_search_embed
from nora.infra.sql.cognitive_graph_schema import GRAPH_EXCHANGE, GRAPH_SEARCH, GRAPH_SEARCH_PLANES
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import install_revocations_in, read_revocations_in
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.subject.sandbox_index import _adoptable_state, _apply_index_image, index_image
from tests.builders import HONG_KONG
from tests.infra.test_graph_search import (
    _POINTER_ROWS,
    _exchange,
    _graph_row,
    _indexed,
    _message,
    worker,
)
from tests.infra.test_graph_search import engine as graph_test_engine
from tests.infra.test_graph_search import llama as graph_llama
from tests.infra.test_item_registration import _PERSON, _UNIT, _registration

engine = graph_test_engine
llama = graph_llama

_WORKER_STATE = {
    "embedding": [1.0, *([0.0] * 2047)], "embedding_model": "generated-model",
    "embedded_at": 100, "embed_attempts": 2, "embed_error": "generated", "embed_input": "text",
}


async def _with_worker_state(engine):
    gid = await _exchange(engine, await _message(engine))
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == gid, GRAPH_SEARCH.c.unit == _UNIT,
        ).values(**_WORKER_STATE))
    return gid


def _worker_state(row):
    return tuple(str(row[field]) for field in _WORKER_STATE)


async def test_graph_search_short_vector_tracks_worker_and_projection(engine, llama):
    _, url = llama
    gid = await _exchange(engine, await _message(engine))
    assert await worker(engine, url).run_once() == len(_POINTER_ROWS) + 1
    match = sa.text("""
        SELECT embedding_prefix = subvector(embedding, 1, 256)::halfvec(256)
          FROM graph_search WHERE unit = :unit AND graph_id = :id
    """)
    async with engine.begin() as conn:
        params = {"unit": _UNIT, "id": gid}
        assert await conn.scalar(match, params) is True
        image = await index_image(conn)
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == gid, GRAPH_EXCHANGE.c.unit == _UNIT,
        ).values(origin_room="new-room"))
        assert await conn.scalar(match, params) is True
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == gid, GRAPH_EXCHANGE.c.unit == _UNIT,
        ).values(text="A synthetic change to the indexed text"))
        unembedded = sa.text("""
            SELECT embedding IS NULL AND embedding_prefix IS NULL
              FROM graph_search WHERE unit = :unit AND graph_id = :id
        """)
        assert await conn.scalar(unembedded, params) is True
        await _apply_index_image(conn, image)
        assert await conn.scalar(match, params) is True


async def test_graph_search_plane_only_change_preserves_worker_state(engine):
    gid = await _with_worker_state(engine)
    before = await _graph_row(engine, gid)
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == gid, GRAPH_EXCHANGE.c.unit == _UNIT,
        ).values(origin_room="next-room"))
    after = await _graph_row(engine, gid)
    assert after["origin_room"] == "next-room"
    assert after["text"] == before["text"]
    assert _worker_state(after) == _worker_state(before)


async def test_graph_search_text_change_requeues(engine):
    gid = await _with_worker_state(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == gid, GRAPH_EXCHANGE.c.unit == _UNIT,
        ).values(text="Edited generated body"))
    row = await _graph_row(engine, gid)
    assert row["text"] == "Edited generated body"
    assert row["embed_attempts"] == 0
    assert all(row[key] is None for key in _WORKER_STATE if key != "embed_attempts")


async def test_sandbox_index_plane_round_trip(engine):
    gid = await _with_worker_state(engine)
    async with engine.begin() as conn:
        image = await index_image(conn)
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == gid,
        ).values(origin_room="stale"))
        assert await index_image(conn) != image
        await _apply_index_image(conn, image)
        assert await index_image(conn) == image
    row = await _graph_row(engine, gid)
    assert row["table_name"] == "graph_exchange"
    assert all(key in row for key in GRAPH_SEARCH_PLANES)


async def test_deferred_forget_evicts_search_and_blocks_worker_inputs(engine, llama):
    _, url = llama
    sentinel = "synthetic revoked sentinel"
    message_id = await _message(engine, sentinel)
    gid = await _exchange(engine, message_id)
    async with engine.connect() as conn:
        picks = await graph_search_embed.pick(conn, limit=10, now_ms=1_800_000_000_000)
        picked, = [item for item in picks if item.id == gid]
    assert picked.id == gid and picked.text.endswith(f": {sentinel}")
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit=_UNIT, author=_PERSON, targets=(message_id,), at=datetime.now(UTC))
    assert gid not in await _indexed(engine)
    assert await worker(engine, url)._one(picked) is None  # a pick won before the commit
    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id == gid, MESSAGES.c.unit == _UNIT,
        ).values(body=sentinel + " after edit"))
        await rebuild_graph_search(conn, _UNIT)
    assert gid not in await _indexed(engine)

    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_SEARCH).values(graph_id=gid, unit=_UNIT, text=sentinel))
    async with engine.connect() as conn:
        picks = await graph_search_embed.pick(conn, limit=10, now_ms=1_800_000_000_000)
        assert {item.id for item in picks} == set(_POINTER_ROWS)
    async with engine.connect() as conn:
        assert not await _adoptable_state(
            conn, "generated-model", unit=_UNIT, eligible_inputs={f"text:{sentinel}"},
        )
    good = await _exchange(engine, await _message(engine, "synthetic permitted control"))
    assert await worker(engine, url).run_once() == len(_POINTER_ROWS) + 1
    assert (await _graph_row(engine, good))["embedding"] is not None


async def test_restore_capture_emits_media_denial_keys_without_payload(engine):
    sentinel = "Synthetic private attachment description"
    digest = sha256(b"synthetic private attachment bytes").hexdigest()
    control = sha256(b"synthetic permitted attachment bytes").hexdigest()
    gid = await _message(engine, "Synthetic forgotten transcript")
    async with engine.begin() as conn:
        native = (await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.unit == _UNIT, MESSAGES.c.graph_id == gid,
        ).values(media_json=json.dumps([{"sha256": digest, "name": sentinel}])).returning(
            MESSAGES.c.id,
        ))).scalar_one()
        await conn.execute(sa.insert(MEDIA_OBJECTS), [
            {"sha256": key, "source": "fixture", "content": content, "created_at_ms": 1}
            for key, content in ((digest, sentinel), (control, "Synthetic visible reading"))
        ])
    media = SqlMediaObjectStore(engine)
    before = await media.get(sha256=digest)
    assert before is not None and before.content == sentinel

    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit=_UNIT, author=_PERSON, targets=(gid,), at=datetime.now(UTC))
    async with engine.begin() as conn:
        overlay = await read_revocations_in(conn)
        assert set(overlay.keys) == {
            (_UNIT, "graph", gid), (_UNIT, "messages", str(native)),
            (_UNIT, "media_objects", digest),
        }
        await install_revocations_in(conn, overlay)
    assert await media.get(sha256=digest) is None
    visible = await media.get(sha256=control)
    assert visible is not None and visible.content == "Synthetic visible reading"


async def test_forget_can_commit_while_embedder_is_running(engine, llama):
    _, url = llama
    message_id = await _message(engine, "synthetic embedder in flight")
    gid = await _exchange(engine, message_id)
    async with engine.connect() as conn:
        picks = await graph_search_embed.pick(conn, limit=10, now_ms=1_800_000_000_000)
        picked, = [item for item in picks if item.id == gid]
    intake = SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine), zone=HONG_KONG)

    async def embed_document(text):
        assert text == picked.text
        async with engine.begin() as conn:
            # Check the actual visibility lock key used by the migration.
            lock = await conn.scalar(sa.text("""
                SELECT pg_try_advisory_xact_lock(hashtextextended(
                    jsonb_build_array(CAST(:unit AS text), CAST(:id AS text))::text, 781507
                ))
            """), {"unit": _UNIT, "id": gid})
            assert lock
        await intake.forget(unit=_UNIT, author=_PERSON, targets=(message_id,), at=datetime.now(UTC))
        return SimpleNamespace(vector=_WORKER_STATE["embedding"], truncated=False)

    job = worker(engine, url)
    job._embedder = SimpleNamespace(embed_document=embed_document)
    assert await job._one(picked) == "ok"
    assert gid not in await _indexed(engine)
