"""Exercise the write-time and rebuilt index with generated PostgreSQL rows."""

import logging
from dataclasses import replace

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestServer
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.embedder import LlamaEmbedder, fingerprint, model_file
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.memory_embed import MemoryEmbedWorker
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import (
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
)
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.memory.domain.registration import AGGREGATE_FAMILIES, SEARCHABLE_SOURCES
from nora.obs.metrics import Metrics
from nora.testing.documents import FakeDocumentReaders
from tests.fakes import answering
from tests.infra.test_item_registration import _PERSON, _ROOM, _UNIT, _registration, _Writer
from tests.infra.test_item_registration import engine as graph_test_engine
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.unit.test_embedder import FakeLlamaServer

MODEL_ID = "model-a.gguf@0000"
MODEL = fingerprint(MODEL_ID)

_POINTER_ROWS = {
    pointer_id(_UNIT, "identity", _PERSON): _PERSON,
    pointer_id(_UNIT, "room", _ROOM): "room",
    pointer_id(_UNIT, "unit", _UNIT): _UNIT,
}

engine = graph_test_engine


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def llama():
    fake = FakeLlamaServer()
    server = TestServer(fake.app())
    await server.start_server()
    try:
        yield fake, str(server.make_url("")).rstrip("/")
    finally:
        await server.close()


def worker(engine, url, *, metrics=None, clock=None):
    return MemoryEmbedWorker(
        engine, LlamaEmbedder(url), model=MODEL, model_file=model_file(MODEL_ID), batch=16,
        metrics=metrics, clock=clock or Clock(),
    )


async def _stay(engine: AsyncEngine, label: str = "Lanternstay") -> str:
    stay_id, place_id = "generated-stay", "generated-stay-place"
    async with engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=1_795_000_000_000, detail={},
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=place_id, unit=_UNIT, kind="aggregate", table_name="presence_derived_places",
        ))
        place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=_PERSON, circle_id="generated-circle", lat=1.0, lng=2.0, radius_m=5.0,
            source_kind="unlabeled", label=label, place_confidence=0.8,
            first_seen_ts=1_795_000_000_000,
            last_seen_ts=1_795_000_100_000, build_id=build, build_lineage={},
            graph_id=place_id, unit=_UNIT, identities=[_PERSON], occurred_at=sa.func.now(),
            valid_from=sa.func.now(), valid_to=sa.func.now(),
        ).returning(PRESENCE_DERIVED_PLACES.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=stay_id, unit=_UNIT, kind="aggregate", table_name="presence_stays",
        ))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id=_PERSON, person_id=_PERSON, circle_id="generated-circle",
            started_ts=1_795_000_000_000, ended_ts=1_795_000_100_000,
            lat=1.0, lng=2.0, radius_m=5.0, fix_count=2, place_id=place,
            build_id=build, build_lineage={}, graph_id=stay_id, unit=_UNIT,
            identities=[_PERSON], occurred_at=sa.func.now(),
            valid_from=sa.func.now(), valid_to=sa.func.now(),
        ))
    return stay_id


async def _message(engine: AsyncEngine, text: str = "Lanternmessage", offset: int = 0) -> str:
    registration = _registration()
    message = replace(_Writer(engine, registration)._message(), body=text)
    message = replace(message, timestamp=message.timestamp + offset)
    row_id = await SqlRecordStore(engine, registration=registration).append(
        message=message, person_id=_PERSON,
    )
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == row_id,
        ))).scalar_one()


async def _exchange(engine: AsyncEngine, message_id: str) -> str:
    async with engine.connect() as conn:
        return (await conn.scalars(sa.select(EDGE.c.src_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id == message_id,
        ))).one()


def _claim(row_id: str, text: str, **changes) -> dict:
    return {
        "id": row_id, "unit": _UNIT, "kind": "claim", "basis": "inferred",
        "reasoning": "deduced", "confidence": "medium", "state": "live",
        "exposure": "internal", "writer": "generated", "part": "fact",
        "content": {"ignored key": [20, False, {"nested": text}]},
        **changes,
    }


async def _indexed(engine: AsyncEngine) -> dict[str, str]:
    async with engine.connect() as conn:
        return dict((await conn.execute(sa.select(
            GRAPH_SEARCH.c.graph_id, GRAPH_SEARCH.c.text,
        ).where(GRAPH_SEARCH.c.unit == _UNIT))).all())


async def test_message_claim_and_entity_are_lexically_searchable_on_write(engine) -> None:
    message_id = await _message(engine)
    writer = SqlCognitiveGraph(engine)
    await writer.create(CLAIM, _claim("claim-lexical", "Lanternclaim"))
    await writer.create(ENTITY, {
        "id": "entity-lexical", "unit": _UNIT, "kind": "entity", "basis": "inferred",
        "reasoning": "deduced", "confidence": "high", "state": "admitted",
        "exposure": "internal", "writer": "generated",
        "name": "Lanternentity", "aliases": ["燈籠節"],
    })
    exchange_id = await _exchange(engine, message_id)
    async with engine.connect() as conn:
        for word, expected in (
            ("Lanternmessage", exchange_id), ("Lanternclaim", "claim-lexical"),
            ("燈籠節", "entity-lexical"),
        ):
            top = await conn.scalar(sa.select(GRAPH_SEARCH.c.graph_id).where(
                GRAPH_SEARCH.c.unit == _UNIT,
            ).order_by(sa.func.similarity(GRAPH_SEARCH.c.text, word).desc()).limit(1))
            assert top == expected
    assert (await _indexed(engine))["claim-lexical"] == "Lanternclaim"


async def test_revision_adds_its_new_text_at_write_time(engine) -> None:
    writer = SqlCognitiveGraph(engine)
    await writer.create(CLAIM, _claim("initial-claim", "Lantern"))
    await writer.revise(CLAIM, _claim("revised-claim", "Harbour", replaces="initial-claim"))
    assert await _indexed(engine) == {"initial-claim": "Lantern", "revised-claim": "Harbour"}


async def test_tombstoned_item_leaves_the_index(engine) -> None:
    graph_id = await _message(engine)
    exchange_id = await _exchange(engine, graph_id)
    assert (await _indexed(engine))[exchange_id].endswith(": Lanternmessage")
    async with engine.begin() as conn:
        removed = await tombstone_items(conn, MESSAGES, MESSAGES.c.graph_id == graph_id)
        assert len(removed) == 1
        assert not await conn.scalar(sa.select(GRAPH_SEARCH.c.graph_id).where(
            GRAPH_SEARCH.c.graph_id == graph_id,
        ))
        remaining = await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.graph_id == exchange_id,
        ))
        assert remaining is None or "Lanternmessage" not in remaining


async def test_exchanges_are_the_only_aggregate_in_the_search_projection(engine) -> None:
    writer = _Writer(engine, _registration())
    await writer.write("presence_fixes")
    graph_id = await _message(engine)
    async with engine.connect() as conn:
        fix_unit = await conn.scalar(sa.select(PRESENCE_FIXES.c.unit))
    assert fix_unit == _UNIT
    assert "presence_fixes" not in SEARCHABLE_SOURCES
    assert AGGREGATE_FAMILIES.keys() & SEARCHABLE_SOURCES.keys() == {
        "activity_session", "graph_deed", "graph_exchange", "presence_stays", "presence_trips",
        "rollup_colocation", "rollup_outing",
    }
    indexed = await _indexed(engine)
    assert graph_id not in indexed
    exchange = {key: text for key, text in indexed.items() if key not in {*_POINTER_ROWS, graph_id}}
    assert len(exchange) == 1 and next(iter(exchange.values())).endswith(": Lanternmessage")


async def test_rebuild_matches_incremental_after_revision_hide_and_tombstone(engine) -> None:
    removed = await _message(engine)
    writer = SqlCognitiveGraph(engine)
    await writer.create(CLAIM, _claim("base-claim", "Lantern"))
    await writer.revise(CLAIM, _claim("new-claim", "Harbour", replaces="base-claim"))
    await writer.create(CLAIM, _claim("hidden-claim", "Hidden", state="hidden"))
    async with engine.begin() as conn:
        await tombstone_items(conn, MESSAGES, MESSAGES.c.graph_id == removed)
    before = await _indexed(engine)
    assert before == {**_POINTER_ROWS, "base-claim": "Lantern", "new-claim": "Harbour"}
    async with engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_SEARCH).where(GRAPH_SEARCH.c.unit == _UNIT))
        await conn.execute(sa.insert(GRAPH_SEARCH).values(
            graph_id=removed, unit=_UNIT, text="Stale projection",
        ))
        await rebuild_graph_search(conn, _UNIT)
    assert await _indexed(engine) == before


async def test_the_worker_embeds_a_row_of_the_graph_from_its_text(engine, llama):
    _, url = llama
    graph_id = await _exchange(engine, await _message(engine))
    assert (await _graph_row(engine, graph_id))["embedding"] is None

    assert await worker(engine, url).run_once() == len(_POINTER_ROWS) + 1

    row = await _graph_row(engine, graph_id)
    assert len(row["embedding"]) == 2048
    assert (row["embedding_model"], row["embed_input"]) == (MODEL, "text")


async def test_an_unavailable_embedder_never_gives_a_node_up(engine, llama):
    """An outage backs a graph row off, never past the cap; it embeds when the server returns."""
    fake, url = llama
    graph_id = await _exchange(engine, await _message(engine))
    clock = Clock()
    w = MemoryEmbedWorker(
        engine, LlamaEmbedder(url), model=MODEL, model_file=model_file(MODEL_ID),
        batch=16, clock=clock,
    )
    assert await w.run_once() == len(_POINTER_ROWS) + 1
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == graph_id,
        ).values(embedding=None, embedding_model=None, embed_attempts=0))
    fake.status, fake.healthy = 503, False
    for _ in range(EMBED_MAX_ATTEMPTS + 2):
        clock.now += 7 * 3600
        assert await w.run_once() == 1, "still picked: never given up"
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(
            GRAPH_SEARCH.c.embedding, GRAPH_SEARCH.c.embed_attempts,
        ).where(GRAPH_SEARCH.c.graph_id == graph_id))).one()
    assert row.embedding is None
    assert row.embed_attempts < EMBED_MAX_ATTEMPTS
    fake.status, fake.healthy = 200, True
    clock.now += 7 * 3600
    assert await w.run_once() == 1
    row = await _graph_row(engine, graph_id)
    assert row["embedding"] is not None
    assert (row["embed_attempts"], row["embed_error"]) == (0, None)



async def test_a_stay_is_a_search_row_naming_who_where_and_when(engine) -> None:
    stay_id = await _stay(engine)
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(
            GRAPH_SEARCH.c.text, GRAPH_SEARCH.c.table_name,
        ).where(GRAPH_SEARCH.c.graph_id == stay_id))).one()
    assert row.table_name == "presence_stays"
    assert "Lanternstay" in row.text and _PERSON in row.text
    assert "2026" in row.text or "1795" in row.text


async def test_episodes_are_queued_for_and_receive_vectors(engine, llama) -> None:
    _, url = llama
    stay_id = await _stay(engine)
    assert await worker(engine, url).run_once() == 1
    row = await _graph_row(engine, stay_id)
    assert len(row["embedding"]) == 2048 and row["embedding_model"] == MODEL


async def test_rebuilding_the_search_index_recreates_episodes_and_never_messages(engine) -> None:
    message_id = await _message(engine)
    exchange_id = await _exchange(engine, message_id)
    stay_id = await _stay(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_SEARCH))
        await rebuild_graph_search(conn, _UNIT)
    indexed = await _indexed(engine)
    assert message_id not in indexed
    assert exchange_id in indexed and stay_id in indexed
    assert "Lanternstay" in indexed[stay_id]
    async with engine.connect() as conn:
        tables = set(await conn.scalars(sa.select(GRAPH_SEARCH.c.table_name)))
    assert "messages" not in tables


async def _graph_row(engine, graph_id):
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == graph_id,
        ))).mappings().one()


async def test_the_worker_refuses_a_wrong_model_then_embeds_the_configured_one(engine, llama):
    fake, url = llama
    graph_id = await _exchange(engine, await _message(engine))
    fake.model_path = "/models/some-other-model.gguf"
    w = worker(engine, url)
    assert await w.run_once() == 0
    assert fake.calls == 0

    fake.model_path = "/models/model-a.gguf"
    assert await w.run_once() == len(_POINTER_ROWS) + 1
    row = await _graph_row(engine, graph_id)
    assert row["embedding"] is not None and row["embedding_model"] == MODEL


async def test_a_restart_clears_only_stale_model_vectors_and_reembeds_them(engine, llama):
    fake, url = llama
    stale_id = await _exchange(engine, await _message(engine, "embedded by the old model"))
    await _message(engine, "embedded by the current model")
    current_id = next(iter(_POINTER_ROWS))
    stale_vector = [-0.5] + [0.0] * 2047
    current_vector = [0.5] + [0.0] * 2047
    old_model = fingerprint("model-b.gguf@1111")
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == stale_id,
        ).values(embedding=stale_vector, embedding_model=old_model,
                 embedded_at=1, embed_input="text"))
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == current_id,
        ).values(embedding=current_vector, embedding_model=MODEL,
                 embedded_at=1, embed_input="text"))

    assert await worker(engine, url).run_once() == len(_POINTER_ROWS)  # All but the current one.

    stale = await _graph_row(engine, stale_id)
    current = await _graph_row(engine, current_id)
    assert fake.calls == len(_POINTER_ROWS)
    assert stale["embedding_model"] == MODEL
    assert list(stale["embedding"]) != stale_vector
    assert (stale["embed_attempts"], stale["embed_error"]) == (0, None)
    assert list(current["embedding"]) == current_vector
    assert current["embedding_model"] == MODEL


async def test_an_outage_stops_the_batch_backs_off_immediately_and_a_rejection_continues(
    engine, llama, caplog,
):
    fake, url = llama
    await _exchange(engine, await _message(engine, "a private sentence one"))
    await _message(engine, "a private sentence two")
    metrics, clock = Metrics(), Clock()
    w = worker(engine, url, metrics=metrics, clock=clock)

    fake.status, fake.healthy = 503, False
    with caplog.at_level(logging.DEBUG):
        assert await w.run_once() == 1
    assert fake.calls == 1
    async with engine.connect() as conn:
        row_ids = tuple(await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id)))
    rows = [await _graph_row(engine, row_id) for row_id in row_ids]
    assert sorted(row["embed_attempts"] for row in rows).count(1) == 1
    assert sum(row["embed_attempts"] == 0 for row in rows) == len(rows) - 1
    failed = max(rows, key=lambda row: row["embed_attempts"])
    assert failed["embed_error"].startswith("unavailable:")
    assert "private" not in caplog.text and "private" not in failed["embed_error"]
    assert metrics.get("nora_memory_embed_total", outcome="unavailable") == 1

    for calls in range(2, len(rows) + 1):
        assert await w.run_once() == 1
        assert fake.calls == calls
    assert await w.run_once() == 0
    assert fake.calls == len(rows)

    fake.status, fake.healthy = 400, True
    clock.now += 7 * 3600
    assert await w.run_once() == len(rows)
    assert metrics.get("nora_memory_embed_total", outcome="rejected") == len(rows)


async def test_an_unexpected_failure_is_recorded_and_given_up_after_the_cap(
    engine, llama, monkeypatch,
):
    _fake, url = llama
    bad = await _exchange(engine, await _message(engine, "a graph row that always breaks"))
    good = await _exchange(
        engine, await _message(engine, "a graph row that embeds", offset=601_000),
    )
    real = LlamaEmbedder.embed_document

    async def _breaks(self, text: str):
        if "breaks" in text:
            raise KeyError("boom")
        return await real(self, text)

    monkeypatch.setattr(LlamaEmbedder, "embed_document", _breaks)
    metrics, clock = Metrics(), Clock()
    w = worker(engine, url, metrics=metrics, clock=clock)

    assert await w.run_once() == len(_POINTER_ROWS) + 2
    bad_row = await _graph_row(engine, bad)
    assert (bad_row["embed_attempts"], bad_row["embed_error"]) == (1, "error:KeyError")
    assert (await _graph_row(engine, good))["embedding"] is not None
    assert metrics.get("nora_memory_embed_total", outcome="error") == 1

    for _ in range(EMBED_MAX_ATTEMPTS - 1):
        clock.now += 7 * 3600
        assert await w.run_once() == 1
    assert metrics.get("nora_memory_embed_total", outcome="given_up") == 1
    clock.now += 7 * 3600
    assert await w.run_once() == 0


async def test_truncation_is_counted_only_when_the_vector_is_stored(
    engine, llama, monkeypatch,
):
    _fake, url = llama
    long_id = await _exchange(engine, await _message(engine, "x" * 9000))
    short_id = await _exchange(engine, await _message(engine, "a short message", offset=601_000))
    metrics = Metrics()
    assert await worker(engine, url, metrics=metrics).run_once() == len(_POINTER_ROWS) + 2
    assert (await _graph_row(engine, long_id))["embedding"] is not None
    assert (await _graph_row(engine, short_id))["embedding"] is not None
    assert metrics.get("nora_memory_embed_total", outcome="ok") == len(_POINTER_ROWS) + 2
    assert metrics.get("nora_memory_embed_truncated_total", kind="graph_search") == 1

    changed_id = await _exchange(engine, await _message(engine, "y" * 9000))
    real = LlamaEmbedder.embed_document

    async def _changed_meanwhile(self, text: str):
        out = await real(self, text)
        async with engine.begin() as conn:
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.graph_id == changed_id,
            ).values(text="short now"))
        return out

    monkeypatch.setattr(LlamaEmbedder, "embed_document", _changed_meanwhile)
    metrics = Metrics()
    assert await worker(engine, url, metrics=metrics).run_once() == 1
    assert (await _graph_row(engine, changed_id))["embedding"] is None
    assert metrics.get("nora_memory_embed_truncated_total", kind="graph_search") == 0


async def test_graph_message_uses_the_same_private_sender_reference_as_the_transcript(scenario):
    from nora.domain.identity import room_handle, sender_handle
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_retrieval_scope import ROOM

    await scenario.item("item:stranger")
    sender = "unmapped-account"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "item:stranger").values(
            sender_id=sender, sender_name="Private label", person_id=None, identities=[],
        ))
    result = await specs(scenario)["graph_read"]("item:stranger")
    text = result["rows"]
    assert sender_handle(sender) in text and room_handle(f"signal:{ROOM}") in text
    assert sender not in text and "Private label" not in text and ROOM not in text


async def test_an_intention_is_found_by_what_it_says(scenario):
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_retrieval_scope import AT, DM
    from tests.infra.test_situation_staleness import intention

    async def put(key, **fields):
        await intention(scenario, key, content=f"Reserve the copper lantern {key}.", **fields)

    search = specs(scenario)["graph_search"]
    rejected = await search("copper lantern", kind="intention")
    assert rejected["status"] in ("ok", "nothing_found"), rejected

    await put("open-here")
    await put("settled-here", state="ended", ended_at=AT, ending="achieved")
    await put("private", origin_room=DM, exposure="operator")
    for query in ({"query": "copper lantern"}, {"exact_terms": ["copper lantern"]}, {}):
        found = await search(kind="intention", **query)
        assert found["status"] == "ok", found
        assert {tuple(key) for key in found["keys"]} == {
            ("intention", "open-here"), ("intention", "settled-here"),
        }
        assert "Reserve the copper lantern" in found["rows"]


async def test_a_forgotten_intention_is_no_longer_found_by_what_it_says(scenario):
    from nora.infra.sql.item_registration import (
        RegistrationScope,
        RuntimeRevisions,
        SqlItemRegistration,
    )
    from nora.memory.adapters.memory_intake import SqlMemoryIntake
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_pass_anchors import NOW
    from tests.infra.test_retrieval_scope import PERSON, UNIT
    from tests.infra.test_situation_staleness import intention

    phrase = "Reserve the copper lantern"
    await intention(scenario, "forgotten-intention", content=phrase)
    await intention(scenario, "search-control", content=phrase)
    search = specs(scenario)["graph_search"]
    filters = {"kind": "intention", "exact_terms": [phrase]}
    before = await search(**filters)
    assert {tuple(key) for key in before["keys"]} == {
        ("intention", "forgotten-intention"), ("intention", "search-control"),
    }

    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    intake = SqlMemoryIntake(scenario.engine, registration, scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten-intention",), at=NOW)

    after = await search(**filters)
    assert after["status"] == "ok"
    assert after["keys"] == [["intention", "search-control"]]


async def test_a_document_is_found_only_where_everything_it_was_made_from_is_known(scenario):
    from nora.app.documents_service import DocumentService
    from nora.domain.lineage import Lineage, document, message
    from nora.infra.sql.documents import SqlDocumentStore
    from nora.memory import ActEnvelope, EffectRecorder, gathering, note_sources
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_pass_leftovers import wiring
    from tests.infra.test_retrieval_scope import (
        AT,
        BOUNDS,
        OTHER_ROOM,
        PERSON,
        READ,
        ROOM,
        UNIT,
        references,
    )
    from tests.unit.test_document_tools import _doc

    _, acts = wiring(scenario, clock=lambda: AT)
    service = DocumentService(
        readers=FakeDocumentReaders(), store=SqlDocumentStore(scenario.engine), records=object(),
        media=object(), media_window=4, room_ids=lambda _, room: frozenset({room}),
        is_person=answering(lambda _: True), writes=EffectRecorder(ActEnvelope(acts)),
        room_unit=lambda *_: UNIT)

    async def publish(title, *looked, **kwargs):
        with gathering(f"signal:{ROOM}"):
            note_sources(*(Lineage.of({"row": (message(f"signal:{room}"),)}) for room in looked))
            made = await service.publish(
                platform="signal", conversation_id=ROOM, person_id=PERSON, written_by="tag",
                raw=_doc(title), **kwargs)
        assert made.status == "ok"
        return made.document_id

    search = specs(scenario)["graph_search"]
    own = await publish("Skytrain itinerary")
    await publish("Harbour itinerary", OTHER_ROOM)

    assert "Skytrain" in (await search(exact_terms=["Skytrain"]))["rows"]
    assert (await search(exact_terms=["Harbour"]))["status"] == "nothing_found"
    # Come upon by its record and not by its words, it is closed too.
    async with scenario.engine.connect() as conn:
        records = dict((await conn.execute(sa.select(
            GRAPH_SEARCH.c.text, GRAPH_SEARCH.c.graph_id,
        ).where(GRAPH_SEARCH.c.table_name == "nora_act_outcome"))).all())
    assert len(records) == 2
    found = await scenario.service().retrieve(READ, references(*records.values()), BOUNDS)
    assert [row.graph_id for row in found.rows] == [
        key for text, key in records.items() if "Skytrain" in text]
    # What is made from it can be told apart from what was made from the talk of its room.
    assert document(f"signal:{ROOM}") in set(found.rows[0].made_from.entries())

    # A revision made from more closes the whole document, the earlier text too.
    await publish("Skytrain timetable", OTHER_ROOM, document_id=own, base_revision=1)
    assert (await search(exact_terms=["Skytrain"]))["status"] == "nothing_found"


async def test_document_outcome_indexes_only_current_active_work_and_refuses_echo(scenario):
    from nora.app.documents_service import DocumentService
    from nora.domain.documents import handle_of
    from nora.infra.sql.documents import SqlDocumentStore
    from nora.memory import ActEnvelope, EffectRecorder
    from nora.memory.adapters.query_engine_search import lexical_ids
    from nora.memory.domain.admission_proposals import Scope
    from nora.memory.domain.query_engine import GraphReadTime
    from nora.memory.domain.retrieval import RetrievalScope
    from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL, PASS
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_pass_leftovers import AUTHORITY, wiring
    from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, PERSON, ROOM, UNIT
    from tests.unit.test_document_tools import _doc

    services, acts = wiring(scenario, clock=lambda: AT)
    store = SqlDocumentStore(scenario.engine)
    service = DocumentService(
        readers=FakeDocumentReaders(),
        store=store, records=object(), media=object(), media_window=4,
        room_ids=lambda _, room: frozenset({room}), is_person=answering(lambda _: True),
        writes=EffectRecorder(ActEnvelope(acts)), room_unit=lambda *_: UNIT,
    )
    search = specs(scenario)["graph_search"]

    async def publish(title, **kwargs):
        return await service.publish(
            platform="signal", conversation_id=ROOM, person_id=PERSON, written_by="tag",
            raw=_doc(title), **kwargs,
        )

    async def entries():
        s = GRAPH_SEARCH.c
        async with scenario.engine.connect() as conn:
            return dict((await conn.execute(sa.select(s.graph_id, s.text).where(
                s.unit == UNIT, s.table_name == "nora_act_outcome",
                s.origin_room == f"signal:{ROOM}",
            ))).all())

    made = await publish("Skytrain itinerary")
    assert made.status == "ok"
    [(key, query)] = (await entries()).items()
    room = f"signal:{ROOM}"
    scope = RetrievalScope(UNIT, room, False, frozenset(), frozenset(), None, {},
                           document_rooms=frozenset({room}))
    async with scenario.engine.connect() as conn:
        assert key in (await lexical_ids(conn, UNIT, GraphReadTime(AT), scope, query)).ids
        assert key not in (await lexical_ids(conn, UNIT, GraphReadTime(AT), None, query)).ids
    await ActEnvelope(acts).record_tool(
        AUTHORITY, 0, {"name": "document_publish", "input": {"spec": _doc("Skytrain itinerary")}},
        "ok", {"content": [{"text": "Skytrain itinerary"}]},
    )
    found = await search(exact_terms=["Skytrain"])
    assert found["status"] == "ok", found
    assert all(word in found["rows"] for word in (
        "Skytrain", "Day 1", "eat ramen", handle_of(made.document_id), "revision 1",
    )), found
    assert str(made.document_id) in (await entries())[key]
    reopened = await service.read(platform="signal", conversation_id=ROOM, person_id=PERSON,
                                  handle=handle_of(made.document_id))
    assert reopened.document_id == made.document_id
    other = specs(scenario, room_id=OTHER_ROOM, scope=None)["graph_search"]
    assert (await other(exact_terms=["Skytrain"]))["status"] == "nothing_found"
    proposal = replace(CLAIM_PROPOSAL, scope=Scope(UNIT), citations=(key,))
    outcome = await services.admission.admit(
        (proposal,), replace(PASS, unit=UNIT, room=f"signal:{ROOM}"), (key,),
    )
    assert getattr(outcome.outcomes[0], "reason", None) == "echo"
    revised = await publish("Railway timetable", document_id=made.document_id, base_revision=1)
    assert revised.status == "ok"
    current = await entries()
    assert list(current) == [key]
    assert "revision 2" in current[key] and "Skytrain" not in current[key]
    assert (await search(exact_terms=["Skytrain"]))["status"] == "nothing_found"
    assert "Railway" in (await search(exact_terms=["Railway"]))["rows"]
    for state in ("archived", "active", "deleted"):
        await store.set_state(document_id=made.document_id, state=state, set_by=PERSON)
        expected = current if state == "active" else {}
        assert await entries() == expected
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.delete(GRAPH_SEARCH).where(GRAPH_SEARCH.c.unit == UNIT))
            await rebuild_graph_search(conn, UNIT)
        assert await entries() == expected
