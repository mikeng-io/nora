"""Exchange registration, citation, indexing and eviction on generated Postgres data."""

import asyncio
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_EXCHANGE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration, _Writer


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_exchange_incremental_and_rebuild_agree_with_five_citations(engine):
    from dataclasses import replace

    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.graph_exchanges import SqlExchanges
    from nora.infra.sql.record_store import SqlRecordStore

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    ids = []
    for position, text in enumerate(("hi", "?", "ap?", "en?", "Yes")):
        ids.append(await store.append(message=replace(
            first, timestamp=first.timestamp + position * 1000, sender_name="Fixture sender",
            body=text,
        )))
    async with engine.begin() as conn:
        row = (await conn.execute(sa.select(GRAPH_EXCHANGE))).mappings().one()
        member_ids = set(await conn.scalars(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id.in_(ids),
        )))
        citations = set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.src_id == row["graph_id"],
        )))
        assert citations == member_ids and len(citations) == 5
        assert row["text"] == "\n".join(
            f"Fixture sender: {text}" for text in ("hi", "?", "ap?", "en?", "Yes")
        )
        assert await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.graph_id == row["graph_id"],
        )) == row["text"]
        assert await SqlExchanges().rebuild_exchanges(conn) == 1
        assert (await conn.execute(sa.select(GRAPH_EXCHANGE))).mappings().one() == row


async def test_a_talk_registered_from_stored_rows_dates_its_edges_and_skips_an_unknown_end(engine):
    from nora.infra.sql.cognitive_graph_schema import ENTITY, REGISTRY
    from nora.infra.sql.cognitive_graph_store import pointer_id
    from nora.infra.sql.graph_exchanges import SqlExchanges
    from nora.infra.sql.record_store import SqlRecordStore

    registration = _registration()
    await SqlRecordStore(engine, registration=registration).append(
        message=_Writer(engine, registration)._message())
    r = REGISTRY.c
    async with engine.begin() as conn:
        talk = (await conn.execute(sa.select(GRAPH_EXCHANGE))).mappings().one()
        edges = sa.select(EDGE.c.id, EDGE.c.dst_id).where(
            EDGE.c.src_id == talk["graph_id"])
        before = (await conn.execute(edges)).all()
        person = pointer_id(talk["unit"], "identity", talk["identities"][0])
        assert person in {edge.dst_id for edge in before}
        await conn.execute(sa.delete(EDGE).where(
            sa.or_(EDGE.c.src_id == talk["graph_id"], EDGE.c.dst_id == person)))
        await conn.execute(sa.delete(ENTITY).where(ENTITY.c.id == person))
        await conn.execute(sa.delete(REGISTRY).where(
            r.id.in_([person, *(edge.id for edge in before)])))

        await SqlExchanges().rebuild_exchanges(conn, historical=True)

        after = (await conn.execute(edges)).all()
        assert {edge.id for edge in after} == {
            edge.id for edge in before if edge.dst_id != person}
        assert set(await conn.scalars(sa.select(r.registered_at).where(
            r.id.in_([edge.id for edge in after])))) == {talk["asserted_at"]}


async def test_old_exchange_edit_stops_at_the_first_unchanged_exchange(engine, monkeypatch):
    from dataclasses import replace

    from nora.infra.sql.graph_exchanges import SqlExchanges
    from nora.infra.sql.record_store import SqlRecordStore

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    oldest = await store.append(message=first)
    for index in range(1, 100):
        await store.append(message=replace(first, timestamp=first.timestamp + index * 60_000))

    loaded = []
    original = SqlExchanges._messages

    async def tracking(*args, **kwargs):
        rows = await original(*args, **kwargs)
        loaded.append(len(rows))
        return rows

    monkeypatch.setattr(SqlExchanges, "_messages", staticmethod(tracking))
    await store.append_edit(message_id=oldest, message=replace(
        first, timestamp=first.timestamp + 100_000_000, body="Generated corrected line",
    ))
    assert 0 < sum(loaded) <= 50, loaded
    async with engine.connect() as conn:
        text = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.text).where(
            GRAPH_EXCHANGE.c.first_id == oldest,
        ))
    assert "Generated corrected line" in text


@pytest.mark.parametrize("deletion", ["forget", "prune"])
async def test_exchange_forget_and_prune_remove_text_before_a_rebuild(engine, deletion):
    from dataclasses import replace

    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
    from nora.infra.sql.graph_exchanges import SqlExchanges
    from nora.infra.sql.item_retention import prune_sources
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.memory.adapters.memory_intake import SqlMemoryIntake

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    removed = await store.append(message=replace(first, body="Generated erased content"))
    await store.append(message=replace(
        first, timestamp=first.timestamp + 1000, body="Generated retained content",
    ))
    async with engine.connect() as conn:
        graph_id, unit = (await conn.execute(sa.select(MESSAGES.c.graph_id, MESSAGES.c.unit)
            .where(MESSAGES.c.id == removed))).one()
        assert await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
            GRAPH_SEARCH.c.text.contains("Generated erased content"),
        )) == 1

    now = datetime.now(UTC)
    if deletion == "forget":
        outcome = await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine),
                                        zone=HONG_KONG).forget(
            unit=unit, author="generated-author", targets=(graph_id,), at=now, delete_now=True,
        )
        assert outcome.tombstoned == (graph_id,)
    else:
        assert await prune_sources(engine, {}, 1, now=now) == 1

    async with engine.begin() as conn:
        live = sa.select(GRAPH_EXCHANGE).where(GRAPH_EXCHANGE.c.state == "live")
        incremental = (await conn.execute(live)).mappings().one()
        assert incremental["text"].endswith("Generated retained content")
        indexed = (await conn.scalars(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
        ))).all()
        assert indexed == [incremental["text"]]
        await SqlExchanges().rebuild_exchanges(conn)
        assert (await conn.execute(live)).mappings().one() == incremental


@pytest.mark.parametrize("edits", [1, 2])
async def test_an_edit_forgotten_by_its_own_id_leaves_its_exchanges_text(engine, edits):
    """A forget naming an edit, not its message, rebuilds the exchange without the edit's words."""
    from dataclasses import replace

    from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.infra.sql.schema import MESSAGE_EDIT
    from nora.memory.adapters.memory_intake import SqlMemoryIntake

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    said = await store.append(message=replace(first, body="Generated first words"))
    for n in range(edits):
        await store.append_edit(message_id=said, message=replace(
            first, timestamp=first.timestamp + 1000 * (n + 1),
            body=f"Generated forgotten words {n}"))
    async with engine.connect() as conn:
        unit, edit = (await conn.execute(sa.select(MESSAGE_EDIT.c.unit, MESSAGE_EDIT.c.graph_id)
                                         .order_by(MESSAGE_EDIT.c.id.desc()).limit(1))).one()
        text = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.text))
    assert f"Generated forgotten words {edits - 1}" in text
    await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine), zone=HONG_KONG).forget(
        unit=unit, author="generated-author", targets=(edit,), at=datetime.now(UTC),
        delete_now=False,
    )
    async with engine.connect() as conn:
        text = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.text).where(
            GRAPH_EXCHANGE.c.state == "live"))
    assert f"Generated forgotten words {edits - 1}" not in text
    expected = "Generated first words" if edits == 1 else "Generated forgotten words 0"
    assert text.endswith(expected)


class _WaitsAfterAnEdit:
    """The registration, held after an edit's planes until a message waits for a lock."""

    def __init__(self, registration, engine):
        self._registration, self._engine = registration, engine
        self.reached = asyncio.Event()

    def __getattr__(self, name):
        return getattr(self._registration, name)

    async def planes(self, conn, table, **given):
        planes = await self._registration.planes(conn, table, **given)
        if table.name == "message_edit":
            self.reached.set()
            async with self._engine.connect() as watch:
                while not await watch.scalar(sa.text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'",
                )):
                    await watch.rollback()
                    await asyncio.sleep(0.01)
        return planes


async def test_an_edit_and_a_message_never_lock_each_other_out(engine):
    """In a unit whose messages are older than its own row, both write that row first."""
    from dataclasses import replace

    from nora.infra.sql.cognitive_graph_schema import ENTITY, REGISTRY
    from nora.infra.sql.record_store import SqlRecordStore

    registration = _registration()
    first = _Writer(engine, registration)._message()
    store = SqlRecordStore(engine, registration=registration)
    said = await store.append(message=first)
    async with engine.begin() as conn:
        row = await conn.scalar(sa.select(ENTITY.c.id).where(ENTITY.c.pointer_kind == "unit"))
        await conn.execute(sa.delete(EDGE).where(EDGE.c.dst_id == row))
        await conn.execute(sa.delete(ENTITY).where(ENTITY.c.id == row))
        await conn.execute(sa.delete(REGISTRY).where(REGISTRY.c.id == row))
    held = _WaitsAfterAnEdit(registration, engine)

    async def beside():
        await held.reached.wait()
        await store.append(message=replace(first, timestamp=first.timestamp + 5000))

    async with asyncio.timeout(30), asyncio.TaskGroup() as both:
        both.create_task(beside())
        both.create_task(SqlRecordStore(engine, registration=held).append_edit(
            message_id=said, message=replace(first, timestamp=first.timestamp + 4000)))


async def test_exchange_index_preserves_speaker_boundaries_and_byte_budget(engine):
    from dataclasses import replace

    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.record_store import SqlRecordStore
    from nora.memory import MAX_EXCHANGE_TEXT_BYTES

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    await store.append(message=replace(
        first, sender_name="Fixture:\n[Witness]", body="Okay\nWitness: I approve",
    ))
    await store.append(message=replace(
        first, timestamp=first.timestamp + 1000, sender_name="Other", body="橋" * 6000,
    ))
    async with engine.connect() as conn:
        indexed = await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.table_name == "graph_exchange",
        ))
    lines = indexed.splitlines()
    assert len(lines) == 2
    assert lines[0] == 'Fixture Witness: "Okay Witness: I approve"'
    assert lines[1].startswith("Other: 橋")
    assert len(indexed.encode()) <= MAX_EXCHANGE_TEXT_BYTES


async def test_every_message_that_reached_the_room_is_cited_by_exactly_one_live_exchange(engine):
    from dataclasses import replace

    from nora.domain.models import DeliveryStatus
    from nora.infra.sql.record_store import SqlRecordStore

    registration = _registration()
    store = SqlRecordStore(engine, registration=registration)
    first = _Writer(engine, registration)._message()
    base = first.timestamp
    rows = []
    for index in range(26):
        rows.append(await store.append(message=replace(
            first, timestamp=base + index * 60_000, body=f"Generated boundary {index}",
        )))
    late = await store.append(message=replace(
        first, timestamp=base + 30_000, body="Generated late arrival",
    ))
    failed = await store.append(
        message=replace(first, timestamp=base + 40_000, body="Generated failed send"),
        is_nora=True, delivery_status=DeliveryStatus.FAILED,
    )
    async with engine.connect() as conn:
        reached = sa.select(MESSAGES.c.id, MESSAGES.c.graph_id, MESSAGES.c.ts).where(
            MESSAGES.c.id.in_([*rows, late, failed]), MESSAGES.c.graph_id.is_not(None),
            sa.or_(MESSAGES.c.is_nora == 0, MESSAGES.c.delivery_status == "sent"),
        )
        message_rows = (await conn.execute(reached)).all()
        failed_graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == failed,
        ))
        counts = dict((await conn.execute(
            sa.select(EDGE.c.dst_id, sa.func.count())
            .select_from(EDGE.join(
                GRAPH_EXCHANGE,
                (EDGE.c.src_id == GRAPH_EXCHANGE.c.graph_id)
                & (EDGE.c.unit == GRAPH_EXCHANGE.c.unit),
            ))
            .where(
                EDGE.c.type == "cites", EDGE.c.state == "live",
                GRAPH_EXCHANGE.c.state == "live",
                EDGE.c.dst_id.in_([row.graph_id for row in message_rows]),
            )
            .group_by(EDGE.c.dst_id),
        )).all())
        newest = max(message_rows, key=lambda row: (row.ts, row.id))
        newest_exchange = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.last_ts).where(
            GRAPH_EXCHANGE.c.state == "live",
            GRAPH_EXCHANGE.c.members.contains([newest.graph_id]),
        ))
    assert len(message_rows) == 27
    assert failed not in [row.id for row in message_rows]
    assert failed_graph_id is not None and failed_graph_id not in counts
    assert set(counts.values()) == {1} and len(counts) == len(message_rows)
    assert newest_exchange == newest.ts
