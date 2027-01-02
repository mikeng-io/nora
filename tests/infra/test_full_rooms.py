"""Every new row records its full room when it is written, and old message rows are placed by
their own platform column."""

import importlib.util
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from nora.agent.delivery_acts import DeliveryActs
from nora.domain.lineage import PLATFORMS, room_key
from nora.domain.models import NormalizedMessage
from nora.domain.tool_call_log import ToolCallLogEntry
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import followed_room_hub, pointer_id, room_hub_ref
from nora.infra.sql.item_registration import ItemPointers, RegistrationScope
from nora.infra.sql.migrations_runner import sync_url_for
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.tool_call_log import SqlToolCallLogStore
from nora.memory import act_pass, active_act_authority, settle_pass
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.app.acts import ActEnvelope
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from nora.memory.domain.admission import Refusal
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.wire import admission
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import TOPIC, _authority
from tests.infra.test_item_registration import (
    _AT,
    _MS,
    _PASS,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
)
from tests.infra.test_item_registration import engine as engine

_FULL = room_key("signal", _ROOM)
_MIGRATION = (Path(__file__).resolve().parents[2]
              / "nora/infra/sql/migrations/versions/0181_full_rooms.py")


async def _bare_rooms(engine) -> dict[str, list[str]]:
    # Every stored room without its platform, by table. A room hub and its search row keep
    # the bare id: they are Nora's own anchor of the room.
    async with engine.connect() as conn:
        columns = (await conn.execute(sa.text("""
            SELECT table_name, column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND column_name IN ('origin_room', 'room')
        """))).all()
        found: dict[str, list[str]] = {}
        for table, column in columns:
            hubs = {
                "entity": " AND pointer_kind IS DISTINCT FROM 'room'",
                "graph_search": " AND graph_id NOT IN "
                                "(SELECT id FROM entity WHERE pointer_kind = 'room')",
            }.get(table, "")
            values = (await conn.execute(sa.text(
                f'SELECT "{column}" FROM "{table}" WHERE "{column}" <> \'\'{hubs}',  # noqa: S608
            ))).scalars()
            bare = [v for v in values if v.partition(":")[0] not in PLATFORMS]
            if bare:
                found[f"{table}.{column}"] = bare
    return found


@pytest.mark.parametrize("name", ITEM_SOURCES)
async def test_a_writer_records_every_room_with_its_platform(engine, name):
    await _Writer(engine, _registration(multiple=True)).write(name)
    assert await _bare_rooms(engine) == {}
    async with engine.connect() as conn:
        hubs = (await conn.execute(sa.select(ENTITY.c.pointer_ref, ENTITY.c.origin_room).where(
            ENTITY.c.pointer_kind == "room",
        ))).all()
    assert all(tuple(hub) == (_ROOM, _ROOM) for hub in hubs)


async def test_a_tool_call_takes_the_pass_room_and_outside_a_pass_records_none(engine):
    registration = _registration()
    engine.update_execution_options(item_registration=registration)
    store = SqlToolCallLogStore(engine)

    def entry(tag: str) -> ToolCallLogEntry:
        return ToolCallLogEntry(
            id=uuid4(), conversation_id=_ROOM, conversation_type="group", tag_id=tag,
            tool_name="test-tool", tool_input={}, tool_result={}, created_at=_AT,
        )

    from nora.memory.app.act_scope import act_pass

    with act_pass(ActAuthority(_UNIT, _PERSON, room=_PASS.room, pass_context=_PASS)):
        await store.append(entry(_PASS.pass_id))
    await store.append(entry("no-pass"))
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.text(
            "SELECT tag_id, unit, origin_room FROM tool_call_log ORDER BY tag_id",
        ))).all()
    assert [tuple(row) for row in rows] == [
        ("no-pass", None, None), (_PASS.pass_id, _UNIT, _FULL),
    ]


async def _hub_sources(engine) -> set[str]:
    # The tables of every row with a live `about` edge to the room hub of the bare id `_ROOM`.
    hub = pointer_id(_UNIT, "room", _ROOM)
    r, e = REGISTRY.c, EDGE.c
    async with engine.connect() as conn:
        return set(await conn.scalars(sa.select(r.table_name).select_from(REGISTRY.join(
            EDGE, (e.src_id == r.id) & (e.unit == r.unit),
        )).where(e.dst_id == hub, e.type == "about", e.state == "live")))


@pytest.mark.parametrize(("platform", "conversation", "linked"), [
    ("signal", _ROOM, True), ("discord", _ROOM, False), ("discord", _FULL, False),
])
async def test_a_message_its_exchange_and_a_deed_join_only_their_own_listed_room_hub(
    engine, platform, conversation, linked,
):
    registration = _registration()
    async with engine.begin() as conn:
        await registration.scope.register_pointers_in(conn)  # Signal's listed hub comes first.
    message = replace(NormalizedMessage(
        platform, conversation, "group", "test-author", None, _MS, "Generated", {},
    ), admitted_unit=_UNIT)
    await SqlRecordStore(engine, registration=registration).append(
        message=message, person_id=_PERSON,
    )
    room = room_key(platform, conversation)
    context = replace(_PASS, room=room, pass_id=f"pass-{platform}")
    authority = ActAuthority(_UNIT, _PERSON, room=room, pass_context=context)
    envelope = ActEnvelope(SqlActStore(engine, registration))
    with act_pass(authority, envelope):
        await envelope.record_tool(
            authority, 0, {"name": "web_search", "toolUseId": "use-1", "input": {}}, "ok", {},
        )
        await settle_pass()
    async with engine.connect() as conn:
        stored = {
            table: await conn.scalar(sa.text(f"SELECT origin_room FROM {table}"))  # noqa: S608
            for table in ("messages", "graph_exchange", "graph_deed")
        } | {"graph_stimulus": await conn.scalar(sa.text(
            "SELECT room FROM graph_stimulus WHERE source = 'messages'",
        ))}
    assert set(stored.values()) == {room}
    # A Discord id that looks like Signal's room keeps its own hub key: the platform goes once.
    assert (pointer_id(_UNIT, "room", room_hub_ref(room)) == pointer_id(_UNIT, "room", _ROOM)) \
        is (conversation == _ROOM)
    linking = {"messages", "graph_exchange", "graph_deed"}
    assert (await _hub_sources(engine) >= linking) if linked else not await _hub_sources(engine)


async def test_a_row_of_the_listed_room_brings_no_other_room_to_its_hub(engine):
    await SqlRecordStore(engine, registration=_registration()).append(message=NormalizedMessage(
        "signal", _ROOM, "group", "test-author", None, _MS, "Generated", {},
    ), person_id=_PERSON)
    async with engine.connect() as conn:
        listed = [await conn.scalar(sa.select(MESSAGES.c.graph_id))]
        assert await followed_room_hub(conn, _UNIT, _FULL, listed) \
            == pointer_id(_UNIT, "room", _ROOM)
        assert await followed_room_hub(conn, _UNIT, f"discord:{_ROOM}", listed) is None


async def test_an_old_bare_exchange_of_a_listed_room_keeps_its_hub_when_refolded(engine):
    from nora.infra.sql.graph_exchanges import SqlExchanges

    old = await _write_old_message(engine, _registration())
    for _ in range(2):
        async with engine.begin() as conn:
            await SqlExchanges().rebuild_exchanges(conn, historical=True)
        assert await _hub_sources(engine) == {"messages", "graph_exchange"}
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(MESSAGES.c.origin_room).where(
            MESSAGES.c.graph_id == old)) == _ROOM


async def test_a_pass_in_an_unlisted_room_writes_nothing_under_the_listed_one(engine):
    persons, policy, guard = _authority()
    registration = _registration()
    delivery = DeliveryActs(
        ActEnvelope(SqlActStore(engine, registration)),
        RegistrationScope(policy, persons), lambda: {},
    )
    message = replace(
        NormalizedMessage("discord", "room-1", "group", "test-author", None, _MS, "Hi", {}),
        admitted_unit="u",
    )
    service = admission(engine, persons, policy, guard, room_slots=FakeRoomSlots({}),
                        content_checks=False, zone=HONG_KONG)
    turn = SimpleNamespace(message=message, tag_id="pass", tagger=None, documents=None,
                           subagents=None, computer=None, asked_about=None)
    with delivery.pass_scope(turn, "called", "", ""):
        active = active_act_authority()
        assert active is not None and active.pass_context is not None
        context = replace(active.pass_context, occasion="wake")
        assert context.room == "discord:room-1"
        result = await service.admit((replace(TOPIC, id="unlisted-topic"),), context, ())
    assert result.outcomes == (Refusal("unresolved_room", "origin_room"),)
    identity = AdmissionIdentity(persons, policy)
    assert await identity.room("room-1", "u") is None
    stored = await identity.stored_room("room-1", "u")
    assert stored is not None and stored.id == "signal:room-1"
    async with engine.connect() as conn:
        for table in ("claim", "intention", "entity", "edge"):
            assert not await conn.scalar(sa.text(
                f"SELECT count(*) FROM {table} WHERE origin_room = 'signal:room-1'",  # noqa: S608
            ))


async def test_an_old_bare_act_still_loads_and_records_its_outcome(engine):
    registration = _registration()
    store = SqlActStore(engine, registration)
    identity = ActIdentity("test-executor", "old-trigger", 0)
    async with engine.begin() as conn:
        planes = await registration.planes(
            conn, NORA_ACT, unit=_UNIT, occurred_at=_AT, identities=(_PERSON,), room=_ROOM,
            key=(identity.id,),
        )
        await conn.execute(sa.insert(NORA_ACT).values(
            **planes, id=identity.id, executor=identity.executor, trigger_id=identity.trigger_id,
            ordinal=0, act_kind="delivery", destination="test-old-destination",
            authority_identity=_PERSON, guarantee="unknown", fulfils=False,
            writer=identity.executor,
        ))
    act = await store.by_destination("test-executor", "test-old-destination")
    assert act is not None and act.authority.room == _ROOM
    await store.observe(act, Outcome("done"))
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.verdict)) == "done"
    with pytest.raises(ValueError, match="platform"):
        await store.reserve(Act(
            ActIdentity("test-executor", "new-trigger", 0), "delivery", "test-destination",
            ActAuthority(_UNIT, _PERSON, room=_ROOM), "unknown",
        ))
    with pytest.raises(ValueError, match="platform"):
        replace(_PASS, room=_ROOM)


async def _write_old_message(engine, registration) -> str:
    # A message as the writer recorded it before rooms carried their platform: a bare origin
    # and an `about` edge to the hub keyed by the bare id.
    graph_id = "item:old-message"
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=_UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGES).values(
            graph_id=graph_id, unit=_UNIT, platform="signal", conversation_id=_ROOM,
            conversation_type="group", origin_room=_ROOM, sender_id="test-old", ts=_MS - 1,
            occurred_at=_AT, asserted_at=_AT, valid_from=_AT, person_id=_PERSON,
            identities=[_PERSON], body="Old", created_at=_AT.isoformat(),
        ))
        await registration.scope.write_about_in(conn, (ItemPointers(
            graph_id, _UNIT, (), _ROOM, _AT, _AT,
        ),))
    return graph_id


def _migrate(url: str) -> None:
    spec = importlib.util.spec_from_file_location("full_rooms_migration", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(sync_url_for(url))
    try:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    finally:
        engine.dispose()


async def test_a_new_message_and_a_migrated_one_share_one_room_hub(engine, clean_pg_url):
    registration = _registration()
    old = await _write_old_message(engine, registration)
    _migrate(clean_pg_url)
    await _Writer(engine, registration).write("messages")
    async with engine.connect() as conn:
        rooms = {row.graph_id: row.origin_room for row in await conn.execute(
            sa.select(MESSAGES.c.graph_id, MESSAGES.c.origin_room),
        )}
        hubs = (await conn.execute(sa.select(ENTITY.c.id).where(
            ENTITY.c.pointer_kind == "room",
        ))).scalars().all()
        about = {row.src_id: row.dst_id for row in await conn.execute(
            sa.select(EDGE.c.src_id, EDGE.c.dst_id).where(
                EDGE.c.type == "about", EDGE.c.dst_id.in_(hubs),
            ),
        )}
    assert set(rooms.values()) == {_FULL}
    assert hubs == [pointer_id(_UNIT, "room", _ROOM)]
    # Both messages and the exchange built over them are about the one hub.
    assert old in rooms and set(rooms) < set(about)
    assert any(source.startswith("aggregate:") for source in about)


_SEED_0168 = """
INSERT INTO registry (id, unit, kind, table_name) VALUES
    ('item:m1', 'u', 'item', 'messages'), ('item:m2', 'u', 'item', 'messages'),
    ('item:m3', 'u', 'item', 'messages'), ('item:d1', 'u', 'item', 'messages'),
    ('item:media', 'u', 'item', 'media_item'),
    ('aggregate:x1', 'u', 'aggregate', 'graph_exchange'),
    ('aggregate:xd', 'u', 'aggregate', 'graph_exchange'),
    ('{hub}', 'u', 'entity', NULL), ('claim:c1', 'u', 'claim', NULL),
    ('intention:i1', 'u', 'intention', NULL), ('edge:m1', 'u', 'edge', NULL),
    ('edge:x1', 'u', 'edge', NULL), ('edge:c1', 'u', 'edge', NULL);
INSERT INTO messages (id, platform, conversation_id, conversation_type, sender_id, ts, unit,
                      graph_id, origin_room, body) VALUES
    (1, 'signal', 'r1', 'group', 'a', 1000, 'u', 'item:m1', 'r1', 'one'),
    (2, 'signal', 'r1', 'group', 'a', 2000, 'u', 'item:m2', 'r1', 'two'),
    (3, 'signal', 'r1', 'group', 'a', 3000, 'u', 'item:m3', 'signal:r1', 'three'),
    (4, 'discord', 'r1', 'group', 'b', 4000, 'u', 'item:d1', 'r1', 'four'),
    (5, 'signal', 'outside', 'group', 'c', 5000, NULL, NULL, 'outside', 'five'),
    (6, 'discord', 'signal:r1', 'group', 'b', 6000, NULL, NULL, 'signal:r1', 'six');
INSERT INTO message_edit (id, message_id, ts, origin_room) VALUES (1, 1, 1100, 'r1');
INSERT INTO message_reaction (id, message_id, sender_id, emoji, ts, origin_room)
    VALUES (1, 4, 'a', '+', 4100, 'r1');
INSERT INTO message_delete (id, message_id, sender_id, ts, origin_room)
    VALUES (1, 2, 'a', 2100, 'r1');
INSERT INTO media_item (message_id, sha256, unit, graph_id, origin_room, media_type)
    VALUES (1, repeat('0', 64), 'u', 'item:media', 'r1', 'image/png');
INSERT INTO graph_exchange (unit, graph_id, platform, conversation_id, text, first_ts, first_id,
                            last_ts, last_id, members, origin_room, kind, basis, writer,
                            exposure, state) VALUES
    ('u', 'aggregate:x1', 'signal', 'r1', 'a: one',
     1000, 1, 2000, 2,
     ARRAY['item:m1', 'item:m2'], 'r1', 'aggregate', 'computed', 'fixture', 'external', 'live'),
    ('u', 'aggregate:xd', 'discord', 'r1', 'b: four',
     4000, 4, 4000, 4,
     ARRAY['item:d1'], 'r1', 'aggregate', 'computed', 'fixture', 'external', 'live');
INSERT INTO entity (id, kind, basis, unit, exposure, writer, state, name, pointer_kind,
                    pointer_ref, origin_room) VALUES
    ('{hub}', 'entity', 'computed', 'u', 'internal', 'fixture', 'admitted', 'room', 'room',
     'r1', 'r1');
INSERT INTO claim (id, kind, basis, unit, exposure, writer, state, part, reasoning, confidence,
                   origin_room, lineage, content) VALUES
    ('claim:c1', 'claim', 'inferred', 'u', 'internal', 'fixture', 'live', 'fact', 'deduced',
     'high', 'signal:r1', '[["message", null, "r1"]]', '{{"text": "fixture"}}');
INSERT INTO intention (id, kind, basis, unit, exposure, writer, state, owner, owed_to, form,
                       delivery_mode, origin_room, holds_while_form, holds_while) VALUES
    ('intention:i1', 'intention', 'committed', 'u', 'internal', 'fixture', 'open', 'nora',
     'nora', 'maintain', 'when_it_comes_up', 'r1', 'predicate',
     '{{"graph_id": "claim:c1", "path": ["state"], "equals": "live"}}');
INSERT INTO edge (id, kind, basis, unit, exposure, writer, state, type, src_id, dst_id,
                  origin_room) VALUES
    ('edge:m1', 'edge', 'computed', 'u', 'internal', 'fixture', 'live', 'about', 'item:m1',
     '{hub}', 'r1'),
    ('edge:x1', 'edge', 'computed', 'u', 'internal', 'fixture', 'live', 'about', 'aggregate:x1',
     '{hub}', 'r1'),
    ('edge:c1', 'edge', 'computed', 'u', 'internal', 'fixture', 'live', 'cites', 'claim:c1',
     'aggregate:x1', 'signal:r1');
"""
_ROOM_TABLES = ("messages", "message_edit", "message_reaction", "message_delete", "media_item",
                "graph_exchange", "graph_search")
_KEPT_TABLES = ("registry", "entity", "claim", "intention", "edge")


def _rows_at(conn: sa.Connection) -> dict[str, list[dict]]:
    found = {}
    for table in (*_ROOM_TABLES, *_KEPT_TABLES):
        columns = {"origin_room", "lineage"} if table not in ("registry",) else {"id"}
        if table == "graph_search":
            columns = {"graph_id", "origin_room", "table_name"}
        elif table == "registry":
            columns = {"id", "unit", "kind", "state"}
        names = ", ".join(sorted(columns | ({"id"} if table not in (
            "media_item", "graph_exchange", "graph_search") else {"graph_id"})))
        found[table] = [dict(row) for row in conn.execute(sa.text(
            f"SELECT {names} FROM {table} ORDER BY 1, 2",  # noqa: S608 — fixed tables
        )).mappings()]
    return found


def test_a_0168_database_upgrades_to_full_rooms_once_and_loses_no_row(pg_admin):
    from alembic import command

    from nora.infra.sql.migrations_runner import alembic_config
    from tests.conftest import _pg_database

    hub = pointer_id("u", "room", "r1")
    with _pg_database(pg_admin, None) as url:
        config = alembic_config(url)
        command.upgrade(config, "0168_document_search")
        sync = sa.create_engine(sync_url_for(url))
        try:
            with sync.begin() as conn:
                conn.exec_driver_sql(_SEED_0168.format(hub=hub))
                written = _rows_at(conn)
            command.upgrade(config, "0179_direct_line_owner")
            with sync.connect() as conn:
                before = _rows_at(conn)
                history = conn.scalar(sa.text("SELECT count(*) FROM row_history"))
            command.upgrade(config, "head")
            with sync.connect() as conn:
                placed = _rows_at(conn)
            _migrate(url)
            with sync.connect() as conn:
                again = _rows_at(conn)
                assert conn.scalar(sa.text("SELECT count(*) FROM row_history")) == history
        finally:
            sync.dispose()

    # 0168 wrote the search rows of exchanges and media with the bare room.
    assert {row["graph_id"]: row["origin_room"] for row in written["graph_search"]
            if row["table_name"] in ("graph_exchange", "media_item")} == {
        "aggregate:x1": "r1", "aggregate:xd": "r1", "item:media": "r1"}
    # The 0168 graph rows reach this revision as they were written.
    assert {t: len(rows) for t, rows in before.items()} == {
        t: len(rows) for t, rows in written.items()}
    assert again == placed
    for table in _KEPT_TABLES:
        assert placed[table] == before[table], table
    def placed_rows(rows: list[dict]) -> list[dict]:
        return [row for row in rows if row.get("table_name") in (None, "graph_exchange",
                                                                  "media_item")]

    for table in _ROOM_TABLES:
        assert len(placed[table]) == len(before[table]), table
        assert {row["origin_room"] for row in placed_rows(placed[table])} <= {
            "signal:r1", "discord:r1", "signal:outside", "discord:signal:r1"}, table
    # Old claims, intentions and room hubs keep what they recorded, search rows included.
    assert [row for row in placed["graph_search"] if row not in placed_rows(placed[
        "graph_search"])] == [row for row in before["graph_search"]
                              if row not in placed_rows(before["graph_search"])]
    by_id = {row["id"]: row["origin_room"] for row in placed["messages"]}
    assert by_id == {1: "signal:r1", 2: "signal:r1", 3: "signal:r1", 4: "discord:r1",
                     5: "signal:outside", 6: "discord:signal:r1"}
    assert placed["message_reaction"][0]["origin_room"] == "discord:r1"
    exchanges = {row["graph_id"]: row["origin_room"] for row in placed["graph_exchange"]}
    assert exchanges == {"aggregate:x1": "signal:r1", "aggregate:xd": "discord:r1"}
    assert {row["graph_id"]: row["origin_room"] for row in placed["graph_search"]
            if row["table_name"] in ("graph_exchange", "media_item")} == {
        **exchanges, "item:media": "signal:r1"}
    # The hub keeps its id, so a full room still finds it.
    assert hub == pointer_id("u", "room", room_hub_ref("signal:r1"))
