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
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    MEDIA_ITEM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.item_registration import ItemPointers, RegistrationScope
from nora.infra.sql.migrations_runner import sync_url_for
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.tool_call_log import SqlToolCallLogStore
from nora.memory import active_act_authority
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.app.acts import ActEnvelope
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from nora.memory.domain.admission import Refusal
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.wire import admission
from nora.testing.room_slots import FakeRoomSlots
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
from tests.infra.test_retrieval_scope import scenario as scenario

_FULL = room_key("signal", _ROOM)
_MIGRATION = (Path(__file__).resolve().parents[2]
              / "nora/infra/sql/migrations/versions/0179_full_rooms.py")


async def _bare_rooms(engine) -> dict[str, list[str]]:
    """Every stored room reference without its platform, by table. A room hub and its search
    row keep the bare id: they are Nora's own anchor of the room."""
    async with engine.connect() as conn:
        columns = (await conn.execute(sa.text("""
            SELECT table_name, column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND column_name IN ('origin_room', 'room')
              AND table_name NOT LIKE 'legacy\\_%' AND table_name <> 'memory_node'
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


async def test_a_message_of_an_unlisted_room_never_joins_a_listed_room_hub(engine):
    registration = _registration()
    unlisted = replace(
        NormalizedMessage("discord", _ROOM, "group", "test-author", None, _MS, "Generated", {}),
        admitted_unit=_UNIT,
    )
    await SqlRecordStore(engine, registration=registration).append(
        message=unlisted, person_id=_PERSON,
    )
    hub = pointer_id(_UNIT, "room", _ROOM)
    async with engine.connect() as conn:
        origin = await conn.scalar(sa.select(MESSAGES.c.origin_room))
        linked = await conn.scalar(sa.select(sa.func.count()).select_from(EDGE).where(
            EDGE.c.dst_id == hub,
        ))
        hubs = await conn.scalar(sa.select(sa.func.count()).select_from(ENTITY).where(
            ENTITY.c.pointer_kind == "room",
        ))
    assert (origin, linked, hubs) == (f"discord:{_ROOM}", 0, 0)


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
                        content_checks=False)
    with delivery.pass_scope(SimpleNamespace(message=message, tag_id="pass", tagger=None),
                             "called", "", ""):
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
    """A message as the writer recorded it before rooms carried their platform: a bare origin
    and an `about` edge to the hub keyed by the bare id."""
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


async def _origins(engine) -> dict[str, list]:
    tables = ("messages", "message_edit", "message_reaction", "message_delete", "media_item",
              "graph_exchange")
    async with engine.connect() as conn:
        found = {table: sorted((await conn.execute(sa.text(
            f"SELECT origin_room FROM {table}",  # noqa: S608 — fixed tuple
        ))).scalars().all()) for table in tables}
        found["graph_search"] = sorted((await conn.execute(sa.text(
            "SELECT origin_room FROM graph_search WHERE table_name IN "
            "('graph_exchange', 'media_item')",
        ))).scalars().all())
    return found


async def test_the_migration_places_old_message_rows_once_and_writes_no_history(
    scenario, clean_pg_url,
):
    registration = _registration()
    for table in ("media_item", "message_edit", "message_reaction", "message_delete"):
        await _Writer(scenario.engine, registration).write(table)
    async with scenario.engine.begin() as conn:
        await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
        await conn.execute(sa.update(MESSAGES).values(origin_room=MESSAGES.c.conversation_id))
        for table in ("message_edit", "message_reaction", "message_delete"):
            await conn.exec_driver_sql(f"UPDATE {table} SET origin_room = '{_ROOM}'")  # noqa: S608
        await conn.execute(sa.update(MEDIA_ITEM).values(origin_room=_ROOM))
        await conn.exec_driver_sql(
            f"UPDATE graph_search SET origin_room = '{_ROOM}' "  # noqa: S608
            "WHERE table_name = 'media_item'",
        )
    await scenario.exchange("old-exchange")
    await _Writer(scenario.engine, registration).write("messages")
    before = await _origins(scenario.engine)
    assert _ROOM in before["media_item"] and "retrieval-room" in before["graph_exchange"]
    async with scenario.engine.connect() as conn:
        history = await conn.scalar(sa.text("SELECT count(*) FROM row_history"))

    _migrate(clean_pg_url)
    placed = await _origins(scenario.engine)
    _migrate(clean_pg_url)

    assert await _origins(scenario.engine) == placed
    assert all(values for values in placed.values())
    assert {room.partition(":")[0] for values in placed.values() for room in values} == {"signal"}
    assert "signal:retrieval-room" in placed["graph_exchange"]
    assert "signal:retrieval-room" in placed["graph_search"]
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT count(*) FROM row_history")) == history
