"""Visual media sightings are scoped graph items searchable from their bytes."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.media import MediaBlob
from nora.domain.models import NormalizedMessage
from nora.infra.blobs.cipher import InvalidTag
from nora.infra.embedder import LlamaEmbedder, fingerprint, model_file
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_SEARCH,
    GRAPH_SEARCH_PLANES,
    MEDIA_ITEM,
)
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationMark,
    install_revocations_in,
)
from nora.infra.sql.item_registration import (
    RegistrationScope,
    SqlItemRegistration,
    item_graph_id,
)
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.memory_embed import MemoryEmbedWorker
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES
from nora.memory.adapters.graph_search import projected_graph_search_rows, rebuild_graph_search
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.memory.wire import memory_intake, read_media_inputs, retrieval
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.test_graph_search import MODEL_ID, Clock
from tests.infra.test_graph_search import llama as graph_llama
from tests.infra.test_item_registration import (
    _PERSON,
    _ROOM,
    _SECOND,
    _UNIT,
    _registration,
)
from tests.infra.test_item_registration import engine as graph_test_engine
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
)
from tests.infra.test_retrieval_scope import scenario as retrieval_scenario
from tests.unit.test_embedder import png_bytes

engine = graph_test_engine
llama = graph_llama
scenario = retrieval_scenario


class _Revisions:
    def current(self):
        return {}


class _Blobs:
    def __init__(self, values: dict[str, bytes]) -> None:
        self.values = values

    async def get(self, *, key: str) -> bytes | None:
        return self.values.get(key)


def _visual_message(writer, sha256: str):
    message = writer._message()
    return replace(
        message,
        media_blobs=(MediaBlob(sha256, "image/png", 8, "generated.png"),),
    )


async def _append_visual(engine: AsyncEngine, registration, *, room: str = _ROOM, sha256: str):
    from tests.infra.test_item_registration import _Writer

    writer = _Writer(engine, registration, room=room)
    return await SqlRecordStore(engine, registration=registration).append(
        message=_visual_message(writer, sha256), person_id=_PERSON,
    )


async def test_each_visual_sighting_inherits_the_carrying_messages_scope(engine):
    registration = _registration(multiple=True)
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    first = await _append_visual(engine, registration, sha256=sha256)
    second = await _append_visual(engine, registration, room="test-room-2", sha256=sha256)

    async with engine.connect() as conn:
        rows = (await conn.execute(
            sa.select(MEDIA_ITEM).order_by(MEDIA_ITEM.c.message_id),
        )).mappings().all()
        messages = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id.in_((first, second)),
        ).order_by(MESSAGES.c.id))).mappings().all()
        edges = (await conn.execute(
            sa.select(EDGE).where(EDGE.c.type == "carries"),
        )).mappings().all()
        search = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().all()

    assert len(rows) == len(edges) == len(search) == 2
    assert {row["message_id"] for row in rows} == {first, second}
    assert rows[0]["graph_id"] != rows[1]["graph_id"]
    assert [row["unit"] for row in rows] == [_UNIT, _SECOND]
    for row, message in zip(rows, messages, strict=True):
        assert row["message_id"] == message["id"]
        assert row["sha256"] == sha256
        for plane in (
            "unit", "origin_room", "identities", "exposure", "occurred_at", "asserted_at",
        ):
            assert row[plane] == message[plane]
        # The message keeps its own lineage; the item names the room it was seen in.
        assert message["lineage"] == {}
        assert row["lineage"] == [["message", None, f"signal:{message['conversation_id']}"]]
    assert {(edge["src_id"], edge["dst_id"], edge["basis"]) for edge in edges} == {
        (message["graph_id"], row["graph_id"], "observed")
        for message, row in zip(messages, rows, strict=True)
    }
    assert {row["text"] for row in search} == {""}
    assert rows[0]["graph_id"] == item_graph_id(
        "media_item", (first, sha256), rows[0]["unit"],
    )


async def test_media_reading_updates_text_without_replacing_the_byte_input(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    await _append_visual(engine, registration, sha256=sha256)

    async with engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=sha256, media_type="image/png", size=8, source="inbound",
            title="Red square", description="A small red square", content="",
            created_at_ms=1,
        ))
        row = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
        assert row["text"] == "Red square A small red square"
        assert row["embedding"] is None

        await rebuild_graph_search(conn, _UNIT)
        rebuilt = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
    assert rebuilt["text"] == row["text"]


async def test_media_rows_embed_bytes_and_keep_their_vectors_when_the_reading_lands(
    engine, llama,
):
    fake, url = llama
    registration = _registration()
    data = png_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    await _append_visual(engine, registration, sha256=sha256)
    worker = MemoryEmbedWorker(
        engine, LlamaEmbedder(url), model=fingerprint(MODEL_ID),
        model_file=model_file(MODEL_ID), batch=16, clock=Clock(),
        blobs=_Blobs({sha256: data}), media_inputs=read_media_inputs,
    )

    assert await worker.run_once() >= 1
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
    assert row["embed_input"] == "bytes"
    assert row["embedding"] is not None, row["embed_error"]
    embedded_at = row["embedded_at"]

    async with engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=sha256, media_type="image/png", size=len(data), source="inbound",
            title="Red square", description="A small red square", content="",
            created_at_ms=1,
        ))
    async with engine.connect() as conn:
        after = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
    assert after["text"] == "Red square A small red square"
    assert after["embedding"] is not None
    assert after["embedded_at"] == embedded_at
    assert any("multimodal_data" in accepted for accepted in fake.accepted)


def _worker(engine, url, blobs, clock=None):
    return MemoryEmbedWorker(
        engine, LlamaEmbedder(url), model=fingerprint(MODEL_ID),
        model_file=model_file(MODEL_ID), batch=16, clock=clock or Clock(), blobs=blobs,
        media_inputs=read_media_inputs,
    )


async def test_a_custody_miss_backs_off_without_a_vector_then_retries(engine, llama):
    _fake, url = llama
    registration = _registration()
    data = png_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    await _append_visual(engine, registration, sha256=sha256)
    clock = Clock()
    blobs = _Blobs({})
    worker = _worker(engine, url, blobs, clock)

    assert await worker.run_once() >= 1
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
    assert row["embedding"] is None
    assert row["embed_input"] == "bytes"
    assert row["embed_error"].startswith("unavailable:")
    assert row["embed_attempts"] < EMBED_MAX_ATTEMPTS

    blobs.values[sha256] = data
    clock.now += 7 * 3600
    assert await worker.run_once() >= 1
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().one()
    assert row["embedding"] is not None
    assert row["embed_error"] is None


class _Failing(_Blobs):
    """A store that raises `error` until it is None."""

    error: Exception | None = None
    #: The one key it fails for, or every key.
    only: str | None = None

    async def get(self, *, key: str) -> bytes | None:
        if self.error is not None and self.only in (None, key):
            raise self.error
        return await super().get(key=key)


async def _tried_too_often(engine, url, blobs):
    """A media row after more tries than a picture has, and a worker for the next one."""
    clock = Clock()
    worker = _worker(engine, url, blobs, clock)
    for _ in range(EMBED_MAX_ATTEMPTS + 2):
        await worker.run_once()
        clock.now += 7 * 3600
    return (await _media_index_rows(engine))[0], worker


async def test_a_picture_outlasts_a_store_that_is_away_for_longer_than_its_tries(engine, llama):
    _fake, url = llama
    data = png_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    await _append_visual(engine, _registration(), sha256=sha256)
    blobs = _Failing({sha256: data})
    blobs.error = ConnectionError("private address")

    row, worker = await _tried_too_often(engine, url, blobs)
    assert row["embedding"] is None and row["embed_attempts"] < EMBED_MAX_ATTEMPTS
    assert row["embed_error"] == "unavailable:media store (ConnectionError)"
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name != "media_item", GRAPH_SEARCH.c.embedding.is_not(None),
        )), "the text beside it was embedded all the same"

    blobs.error = None
    await worker.run_once()
    [row] = await _media_index_rows(engine)
    assert row["embedding"] is not None and row["embed_error"] is None


@pytest.mark.parametrize("newest", [True, False])
async def test_a_picture_that_can_never_be_read_keeps_no_other_out(engine, llama, newest):
    _fake, url = llama
    registration = _registration(multiple=True)
    data = png_bytes()
    healthy, broken = hashlib.sha256(data).hexdigest(), "ab" * 32
    for sha256, room in zip((healthy, broken) if newest else (broken, healthy),
                            (_ROOM, "test-room-2"), strict=True):
        await _append_visual(engine, registration, sha256=sha256, room=room)
    blobs = _Failing({healthy: data})
    blobs.error, blobs.only = OSError("unreadable"), broken

    await _tried_too_often(engine, url, blobs)
    assert sorted(row["embedding"] is not None for row in await _media_index_rows(engine)) == [
        False, True]


async def test_a_picture_whose_stored_bytes_are_damaged_is_given_up(engine, llama):
    _fake, url = llama
    await _append_visual(engine, _registration(), sha256="ab" * 32)
    blobs = _Failing({})
    blobs.error = InvalidTag()
    row, _ = await _tried_too_often(engine, url, blobs)
    assert row["embed_attempts"] == EMBED_MAX_ATTEMPTS


async def _media_index_rows(engine):
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ))).mappings().all()


async def test_hiding_the_carrying_message_removes_the_media_index_row_and_rebuild_respects_it(
    engine,
):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    row_id = await _append_visual(engine, registration, sha256=sha256)
    assert len(await _media_index_rows(engine)) == 1

    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(
            hidden_at=int(datetime.now(UTC).timestamp() * 1000),
        ))
    assert await _media_index_rows(engine) == []

    async with engine.begin() as conn:
        await rebuild_graph_search(conn, _UNIT)
    assert await _media_index_rows(engine) == []


async def test_forgetting_the_carrying_message_removes_the_media_index_row(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    row_id = await _append_visual(engine, registration, sha256=sha256)
    async with engine.connect() as conn:
        message_graph = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == row_id,
        ))
    assert len(await _media_index_rows(engine)) == 1

    intake = memory_intake(engine, registration, zone=HONG_KONG)
    await intake.forget(
        unit=_UNIT, author=_PERSON, targets=(message_graph,), at=datetime.now(UTC),
    )
    assert await _media_index_rows(engine) == []


async def test_media_revocation_removes_the_index_row_and_lifting_it_restores_it(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    row_id = await _append_visual(engine, registration, sha256=sha256)
    assert len(await _media_index_rows(engine)) == 1

    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "VALUES (:unit, :sha256, 'messages', :owner)"
        ), {"unit": _UNIT, "sha256": sha256, "owner": str(row_id)})
    assert await _media_index_rows(engine) == []

    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "DELETE FROM graph_media_revocation WHERE unit = :unit AND sha256 = :sha256"
        ), {"unit": _UNIT, "sha256": sha256})
    assert len(await _media_index_rows(engine)) == 1


async def test_retention_removes_the_media_item_and_its_index_row(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    row_id = await _append_visual(engine, registration, sha256=sha256)
    assert len(await _media_index_rows(engine)) == 1

    async with engine.begin() as conn:
        removed = await tombstone_items(conn, MESSAGES, MESSAGES.c.id == row_id)
        assert len(removed) == 1
    assert await _media_index_rows(engine) == []
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MEDIA_ITEM)) == 0


async def _append_scenario_visual(
    scenario, room: str, person: str, sha256: str, *, media_type: str = "image/png",
) -> int:
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons), _Revisions(),
    )
    timestamp = int(AT.timestamp() * 1000)
    message = NormalizedMessage(
        "signal", room, "group", "fixture-sender", None, timestamp, "", {},
        media_blobs=(MediaBlob(sha256, media_type, 8, None),),
    )
    return await SqlRecordStore(scenario.engine, registration=registration).append(
        message=message, person_id=person,
    )


async def test_a_text_query_embedding_hits_an_undescribed_image_and_reads_its_message_in_scope(
    scenario,
):
    data = png_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    visible_message = await _append_scenario_visual(scenario, ROOM, PERSON, sha256)
    hidden_message = await _append_scenario_visual(scenario, OTHER_ROOM, OTHER, sha256)
    async with scenario.engine.connect() as conn:
        media = (await conn.execute(sa.select(
            MEDIA_ITEM.c.message_id, MEDIA_ITEM.c.graph_id, MEDIA_ITEM.c.origin_room,
        ).order_by(MEDIA_ITEM.c.message_id))).all()
    assert len(media) == 2
    visible = next(row for row in media if row.message_id == visible_message)
    hidden = next(row for row in media if row.message_id == hidden_message)
    assert visible.graph_id != hidden.graph_id

    query = "an undescribed crimson polygon"
    vector = [1.0, *([0.0] * 2047)]
    model = "fixture-media-model"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "media_item",
        ).values(embedding=vector, embedding_model=model, embed_input="bytes", embedded_at=1))
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    service = retrieval(
        scenario.engine, access, lineage, FakeQueryEmbedder({query: vector}), model, zone=HONG_KONG,
    )

    result = await service.retrieve(READ, RetrievalAnchors(query=query), BOUNDS, now=AT)

    assert result.status in ("ok", "partial"), result
    assert "time_window" not in result.limits, result
    rows = {row.graph_id: row for row in result.rows}
    assert visible.graph_id in rows
    assert hidden.graph_id not in rows
    item = rows[visible.graph_id]
    assert item.source == "media_item"
    assert item.content["media_fetch"] == sha256[:6]
    assert (PERSON, "author") in {(entry.id, entry.role) for entry in item.identities}
    assert item.occurred_at == AT
    carrying = next((edge for edge in item.edges if edge.type == "carries"), None)
    assert carrying is not None
    assert carrying.source in rows
    message = rows[carrying.source]
    assert message.source == "messages"
    assert (PERSON, "author") in {(entry.id, entry.role) for entry in message.identities}
    assert message.occurred_at == AT
    assert all(row.origin_room != OTHER_ROOM for row in result.rows)


@pytest.mark.parametrize("media_type", ["audio/mpeg", "application/pdf"])
async def test_non_visual_attachments_do_not_become_media_items(engine, media_type):
    registration = _registration()
    sha256 = hashlib.sha256(b"generated").hexdigest()
    from tests.infra.test_item_registration import _Writer

    writer = _Writer(engine, registration)
    message = replace(
        writer._message(),
        media_blobs=(MediaBlob(sha256, media_type, 8, "generated.bin"),),
    )
    await SqlRecordStore(engine, registration=registration).append(
        message=message, person_id=_PERSON,
    )
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MEDIA_ITEM)) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES)) == 1


async def test_the_same_image_twice_in_one_message_keeps_the_message_and_one_item(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    from tests.infra.test_item_registration import _Writer

    blob = MediaBlob(sha256, "image/png", 8, "generated.png")
    message = replace(_Writer(engine, registration)._message(), media_blobs=(blob, blob))
    row_id = await SqlRecordStore(engine, registration=registration).append(
        message=message, person_id=_PERSON,
    )

    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES)) == 1
        items = (await conn.execute(sa.select(MEDIA_ITEM.c.message_id, MEDIA_ITEM.c.sha256))).all()
        edges = await conn.scalar(sa.select(sa.func.count()).where(EDGE.c.type == "carries"))
    assert items == [(row_id, sha256)]
    assert edges == 1
    assert len(await _media_index_rows(engine)) == 1


async def test_a_dm_images_item_keeps_dm_lineage_and_stays_out_of_a_group_room(scenario):
    data = png_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons), _Revisions(),
    )
    message = NormalizedMessage(
        "signal", DM, "dm", DM, None, int(AT.timestamp() * 1000), "", {},
        media_blobs=(MediaBlob(sha256, "image/png", 8, "generated.png"),),
    )
    await SqlRecordStore(scenario.engine, registration=registration).append(
        message=message, person_id=OTHER,
    )
    async with scenario.engine.connect() as conn:
        item = (await conn.execute(sa.select(MEDIA_ITEM))).mappings().one()
    assert item["lineage"] == [["message", None, f"signal:{DM}"]]

    query = "an undescribed direct-message photo"
    vector = [1.0, *([0.0] * 2047)]
    model = "fixture-media-model"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == item["graph_id"],
        ).values(embedding=vector, embedding_model=model, embed_input="bytes", embedded_at=1))
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    service = retrieval(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        FakeQueryEmbedder({query: vector}), model, zone=HONG_KONG,
    )

    async def found(room: str) -> set[str]:
        result = await service.retrieve(
            ReadingRoom("signal", room), RetrievalAnchors(query=query), BOUNDS, now=AT,
        )
        assert result.status in ("ok", "partial", "nothing_found"), result
        return {row.graph_id for row in result.rows}

    assert item["graph_id"] in await found(DM)  # positive control: the vector path reaches it
    assert item["graph_id"] not in await found(OTHER_ROOM)


async def test_the_sandbox_projection_of_a_media_row_matches_the_live_index_row(engine):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    await _append_visual(engine, registration, sha256=sha256)

    async with engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=sha256, media_type="image/png", size=8, source="inbound",
            title="Red square", description="A small red square", content="",
            created_at_ms=1,
        ))
    live = (await _media_index_rows(engine))[0]

    async with engine.connect() as conn:
        projected = [
            row for row in await projected_graph_search_rows(conn, _UNIT)
            if row[0] == live["graph_id"]
        ]
    columns = ("graph_id", "unit", "text", *GRAPH_SEARCH_PLANES)
    assert projected == [tuple(live[name] for name in columns)]


@pytest.mark.parametrize("kind", ["media_objects", "messages"])
async def test_installing_a_restore_overlay_evicts_a_revoked_media_row(engine, kind):
    registration = _registration()
    sha256 = hashlib.sha256(png_bytes()).hexdigest()
    row_id = await _append_visual(engine, registration, sha256=sha256)
    assert len(await _media_index_rows(engine)) == 1

    key = sha256 if kind == "media_objects" else str(row_id)
    overlay = RestoreRevocations(
        RevocationMark("synthetic", 1, datetime.now(UTC)), ((_UNIT, kind, key),),
    )
    async with engine.begin() as conn:
        await install_revocations_in(conn, overlay)
    assert await _media_index_rows(engine) == []
