"""Direct restored readers obey the installed native-identity overlay."""

import json
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from nora.domain.models import EditTarget
from nora.domain.transcript_history import RecordQuery
from nora.infra.sql.audit import SqlRecordStore, reaction_states
from nora.infra.sql.cognitive_graph_schema import GRAPH_RESTORE_REVOCATION, REGISTRY
from nora.infra.sql.computer_events import SqlComputerEventStore
from nora.infra.sql.computer_sessions import SqlComputerSessionStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import METADATA
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory.adapters.act_store import SqlActStore
from nora.subject.sandbox_roster import RecordedRoster
from nora.testing import FakeSandboxRuntime
from tests.infra.test_item_registration import _registration
from tests.integration.snapshot_rows import APPEND, MS0, ROWS
from tests.unit import test_computer_sessions_tools as computer_tools
from tests.unit import test_transcript_before as transcript_tools
from tests.unit.test_transcript_before import persons as persons

computer_people = computer_tools.persons


@pytest.fixture
async def engine(clean_pg_url):
    db = create_sql_engine(clean_pg_url)
    db.update_execution_options(item_registration=_registration())
    try:
        yield db
    finally:
        await db.dispose()


async def _insert(conn, name, row):
    await conn.execute(sa.insert(METADATA.tables[name]).values(row))


async def _deny(conn, name, key, unit=""):
    await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
        unit=unit, key_kind=name, key_value=str(key),
    ))


async def test_computer_session_list_withholds_revoked_run(engine, computer_people):
    tools = computer_tools._tools(
        computer_people, runtime=FakeSandboxRuntime(), events=SqlComputerEventStore(engine),
        sessions=SqlComputerSessionStore(engine), question="Synthetic task",
    )
    await tools["computer_write"](path="retained-file.txt", content="Generated data")
    await tools["computer_run"](command="echo withheld-run")
    before = await tools["computer_session_list"]()
    assert "echo withheld-run" in str(before) and "retained-file.txt" in str(before)
    async with engine.begin() as conn:
        events = METADATA.tables["computer_events"]
        ran = (await conn.scalars(sa.select(events.c.id).where(
            events.c.tool == "computer_run",
        ))).all()
        assert len(ran) == 2
        for key in ran:
            await _deny(conn, events.name, key)
    after = await tools["computer_session_list"]()
    assert after["status"] == "ok" and "retained-file.txt" in str(after)
    assert "echo withheld-run" not in str(after)


async def test_edit_target_keeps_the_native_key_without_revoked_payload(engine):
    store = SqlRecordStore(engine)
    affected = {**ROWS["messages"](0), "body": "Withheld source", "platform_message_id": "held"}
    control = {**ROWS["messages"](1), "body": "Retained source", "platform_message_id": "control"}
    async with engine.begin() as conn:
        await _insert(conn, "messages", affected)
        await _insert(conn, "messages", control)

    async def edit_target(key):
        return await store.find_edited(conversation_id="g1", target=EditTarget(message_id=key),
                                       sender_id=affected["sender_id"])

    before = await edit_target("held")
    assert before is not None and before.body == "Withheld source"
    async with engine.begin() as conn:
        await _deny(conn, "messages", affected["id"])
    target = await edit_target("held")
    assert target is not None and target.id == affected["id"] and target.hidden
    assert "Withheld source" not in str(target)
    retained = await edit_target("control")
    assert retained is not None and retained.body == "Retained source" and not retained.hidden


async def test_restored_roster_excludes_hidden_and_revoked_speakers(engine):
    now = datetime.fromtimestamp((MS0 + 1000) / 1000, UTC)
    roster = RecordedRoster(platform="signal", database_url=engine.url.render_as_string(
        hide_password=False,
    ), now=now)
    async with engine.begin() as conn:
        for number in range(3):
            await _insert(conn, "messages", ROWS["messages"](number))
    assert (await roster.roster(conversation_id="g1")).members == tuple(
        frozenset({f"s{number}"}) for number in range(3)
    )
    async with engine.begin() as conn:
        await conn.execute(sa.update(METADATA.tables["messages"]).where(
            METADATA.tables["messages"].c.id == 1000,
        ).values(hidden_at=MS0 + 300))
        await _deny(conn, "messages", 1001)
    assert (await roster.roster(conversation_id="g1")).members == (frozenset({"s2"}),)


@pytest.mark.parametrize("lookup", ["get", "lookup", "search", "by_prefix", "lookup_prefix"])
async def test_restored_media_reads_deny_a_revoked_attachment(engine, lookup):
    row = ROWS["media_objects"](1)
    sha = row["sha256"]
    async with engine.begin() as conn:
        await _insert(conn, "media_objects", row)
    store = SqlMediaObjectStore(engine)
    method = getattr(store, lookup)
    args = {
        "get": {"sha256": sha},
        "lookup": {"sha256s": (sha,)},
        "search": {"query": row["description"]},
        "by_prefix": {"handle": sha[:24]},
        "lookup_prefix": {"handle": sha[:24]},
    }[lookup]
    before = await method(**args)
    assert getattr(before, "objects", before)
    async with engine.begin() as conn:
        await _deny(conn, "media_objects", sha)
    after = await method(**args)
    assert not getattr(after, "objects", after)


@pytest.mark.parametrize("kind", ["media", "image"])
async def test_transcript_kind_ignores_a_revoked_attachment(engine, persons, kind):
    store = SqlRecordStore(engine)
    sha = "c0" * 32
    target = {**ROWS["messages"](0), "body": "Revoked attachment caption",
              "ts": transcript_tools._at(24, 18, 0), "media_json": json.dumps([
        {"sha256": sha, "media_type": "image/png", "size": 1},
    ])}
    control = {**ROWS["messages"](1), "body": "Visible attachment caption",
               "ts": transcript_tools._at(24, 18, 1), "media_json": json.dumps([
        {"sha256": "c1" * 32, "media_type": "image/png", "size": 1},
    ])}
    async with engine.begin() as conn:
        await _insert(conn, "messages", target)
        await _insert(conn, "messages", control)
    tool = transcript_tools._transcript_read(persons, store)
    before = await transcript_tools._call(tool, kind=kind)
    assert [row["body"] for row in before["messages"]] == [target["body"], control["body"]]
    async with engine.begin() as conn:
        await _deny(conn, "media_objects", sha)
    after = await transcript_tools._call(tool, kind=kind)
    assert [row["body"] for row in after["messages"]] == [control["body"]]
    assert sha not in str(after)


async def test_restored_pass_items_deny_revoked_output_act_and_outcome(engine):
    unit, pass_id = "u", "generated-pass-0"
    async with engine.begin() as conn:
        for name in ("nora_act", "nora_act_outcome", "nora_pass_output"):
            row = APPEND[name](0)
            if name == "nora_act":
                row["pass"] = pass_id
            await conn.execute(sa.insert(REGISTRY).values(
                unit=unit, id=row["graph_id"], kind="item", table_name=name,
            ))
            await _insert(conn, name, row)
    store = SqlActStore(engine, _registration())
    assert len(await store.read_pass_items(unit, pass_id)) == 3
    async with engine.begin() as conn:
        await _deny(conn, "nora_act_outcome", 0, unit)
        await _deny(conn, "nora_pass_output", APPEND["nora_pass_output"](0)["id"], unit)
    assert len(await store.read_pass_items(unit, pass_id)) == 1
    async with engine.begin() as conn:
        await _deny(conn, "nora_act", APPEND["nora_act"](0)["id"], unit)
    assert await store.read_pass_items(unit, pass_id) == ()


@pytest.mark.parametrize("table", ["message_reaction", "platform_observation", "message_delete"])
async def test_restored_record_readers_deny_a_revoked_touch(engine, table):
    message, touch = ROWS["messages"](0), ROWS[table](0)
    message_id = message["id"]
    rooms = (("signal", "g1"),)
    scope = RecordQuery(rooms, MS0 - 1, MS0 + 1)
    async with engine.begin() as conn:
        await _insert(conn, "messages", message)
        await _insert(conn, table, touch)
        if table != "message_delete":
            assert await reaction_states(conn, [message_id])
    query = SqlTranscriptHistory(engine)
    if table != "platform_observation":
        assert await query.by_refs(rooms=rooms, refs=((table, touch["id"]),))
    async with engine.begin() as conn:
        await _deny(conn, table, touch["id"])
        assert await reaction_states(conn, [message_id]) == {}
    (found,), _, _ = await query.query(scope)
    assert found.row.body == message["body"] and not found.deleted
    if table != "platform_observation":
        assert not await query.by_refs(rooms=rooms, refs=((table, touch["id"]),))
    records = SqlRecordStore(engine, registration=_registration())
    by_id, deletes = await records.by_ids(platform="signal", conversation_id="g1", ids=[message_id])
    assert list(by_id) == [message_id] and not deletes
