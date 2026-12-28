"""The registry's tables: what the import leaves in them, what they refuse and what they keep."""

import asyncio
from dataclasses import asdict, replace
from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace
from urllib.parse import unquote
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from nora.app.registry_cli import run_compare, run_import
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.registry_rows import RegistryRefusedError
from nora.infra.sql import create_sql_engine
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_MEMBERSHIP,
    MANAGED_OPERATION,
    MANAGED_PERSON,
    RESOURCE_CHANNEL_LISTING,
    RESOURCE_CHANNEL_OBSERVATION,
)
from nora.people import import_registry
from nora.people.app.registry_change import change_registry
from nora.people.app.registry_from_file import rows_from_policy
from tests.unit.registry_shape import (
    BOTS,
    CLUB,
    DESK,
    LAB,
    MUSIC,
    OBSERVED,
    POLICY,
    VOICE,
    compared,
    directory,
    file_policy,
)

DESK_KEY = f"discord/{CLUB}/{DESK}"
KEYS = """
WITH keys AS (
    SELECT id, slug AS key FROM resource WHERE slug IS NOT NULL
    UNION ALL SELECT coalesce(space_id, room_id), platform || '/' || native_id
      FROM platform_address WHERE use = 'space' OR is_main)
"""
TREE = sa.text(KEYS + "SELECT kind, own.key, parent_kind, up.key FROM resource_tree "  # noqa: S608 - constant
               "JOIN keys own USING (id) JOIN keys up ON up.id = parent_id")
HISTORY = sa.text(
    "SELECT count(*) FROM row_history WHERE table_name IN ('resource', 'unit', 'space', 'room', "
    "'platform_address', 'tool_permit', 'managed_operation')")


@pytest.fixture
async def engine(clean_pg_url):
    made = create_sql_engine(clean_pg_url)
    async with made.begin() as conn:
        await conn.execute(
            sa.insert(RESOURCE_CHANNEL_OBSERVATION), [asdict(row) for row in OBSERVED])
        await conn.execute(sa.insert(RESOURCE_CHANNEL_LISTING), [
            {"guild_id": guild, "listed_at": datetime.now(UTC)} for guild in (CLUB, LAB)])
    yield made
    await made.dispose()


def asked(name):
    return OperationRecord(
        operation_id=name, kind="generated", state=OperationJournalState.COMPLETE,
        steps=MappingProxyType({}), actor="ada")


async def bring(engine, file):
    return await import_registry(
        SqlRegistryRecord(engine), file, OBSERVED, directory(), apply=True)


async def test_the_import_leaves_the_files_registry_and_twice_changes_nothing(engine, tmp_path):
    file = file_policy(tmp_path)
    record = SqlRegistryRecord(engine)

    assert await bring(engine, file)
    rows = await record.read()
    assert rows == rows_from_policy(file, OBSERVED) and len(rows.rooms) == 40
    assert compared(file, rows) == []
    async with engine.connect() as conn:
        tree = {tuple(row) for row in await conn.execute(TREE)}
        before = await conn.scalar(HISTORY)
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MANAGED_OPERATION)) == 1
    kinds = {"room": "group_room"}
    assert {(kinds.get(kind, kind), key, kinds.get(up, up), parent)
            for kind, key, up, parent in tree} == {
        (held.address.kind.value, unquote(held.address.key), held.parent.kind.value,
         unquote(held.parent.key))
        for held in file.registry.registered()
        if held.parent is not None and held.address.kind.value != "direct_room"}

    assert not await bring(engine, file)
    async with engine.connect() as conn:
        assert await conn.scalar(HISTORY) == before


async def test_rows_that_say_something_else_are_left_and_refuse_the_import(engine, tmp_path):
    file = file_policy(tmp_path)
    record = SqlRegistryRecord(engine)
    await bring(engine, file)

    def rename(rows):
        [desk] = [room for room in rows.rooms if room.key == DESK_KEY]
        return replace(rows, rooms=rows.rooms - {desk} | {replace(desk, label="Info")})

    assert await change_registry(record, asked("renamed"), rename)
    changed = await record.read()
    with pytest.raises(RegistryRefusedError) as refused:
        await bring(engine, file)
    assert f"room {DESK_KEY}: label differs" in refused.value.reasons
    assert await record.read() == changed


async def test_what_is_named_and_not_imported_refuses_it_and_nothing_is_written(engine, tmp_path):
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
        await conn.execute(sa.insert(ACCESS_STATEMENT), [
            {"subject_id": "ada", "action": "view", "resource_kind": "group_room",
             "resource_key": key, "effect": "allow", "source": "authored", "operation_id": "o"}
            for key in (DESK_KEY, "signal/gone")])
        await conn.execute(sa.insert(MANAGED_MEMBERSHIP), [
            {"person_id": "ada", "scope_kind": "room", "scope_id": scope, "state": "left",
             "source": "roster"} for scope in ("telegram/-4000001", "telegram/-77")])
    with pytest.raises(RegistryRefusedError) as refused:
        await bring(engine, file_policy(tmp_path))
    assert refused.value.reasons == (
        "a membership names room telegram/-77, which is not registered",
        "a statement names room signal/gone, which is not registered",
    )
    async with engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT count(*) FROM resource")) == 0
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MANAGED_OPERATION)) == 0


async def test_a_change_names_its_operation_and_the_home_can_move(engine, tmp_path):
    record = SqlRegistryRecord(engine)
    await bring(engine, file_policy(tmp_path))

    def move(rows):
        club = {room.key: room for room in rows.rooms if room.unit_key == "club"}
        old, new = club["telegram/-1001000000002"], club["whatsapp/120360000000000001%40g.us"]
        kept = frozenset(row for row in rows.addresses if row.native_id != f"{CLUB}/{BOTS}")
        return replace(rows, addresses=kept, rooms=rows.rooms - {old, new} | {
            replace(old, is_home=False), replace(new, is_home=True)})

    assert await change_registry(record, asked("moved"), move)
    rows = await record.read()
    assert [room.key for room in rows.rooms if room.is_home and room.unit_key == "club"] == [
        "whatsapp/120360000000000001%40g.us"]
    async with engine.connect() as conn:
        touched = set(await conn.scalars(sa.text(
            KEYS + "SELECT key FROM resource "  # noqa: S608 - constant text
            "JOIN keys USING (id) JOIN managed_operation o "
            "ON o.id = resource.operation_id WHERE o.operation_id = 'moved'")))
        # The instance is marked by every change: its mark is the registry's revision.
        assert touched == {"instance", "telegram/-1001000000002",
                           "whatsapp/120360000000000001@g.us",
                           f"discord/{CLUB}"}
        was = await conn.scalar(sa.text(
            "SELECT image->>'is_home' FROM row_history WHERE table_name = 'room' "
            "AND superseded_at IS NOT NULL AND image->>'id' = (SELECT room_id::text "
            "FROM platform_address WHERE native_id = '-1001000000002')"))
        assert was == "true"

    def remove(rows):
        return replace(rows, permits=frozenset(), rooms=frozenset(), addresses=frozenset())

    with pytest.raises(RegistryRefusedError, match="it is retired, never removed"):
        await change_registry(record, asked("removed"), remove)
    assert await record.read() == rows


def _with(rows, table, **changes):
    """The rows with some of a table's changed: `{native id or key: its new values}`."""
    held = getattr(rows, table)
    by = {getattr(row, "native_id", None) if table == "addresses" else row.key: row
          for row in held}
    named = changes["of"]
    return replace(rows, **{table: held - {by[key] for key in named} | {
        replace(by[key], **values) for key, values in named.items()}})


BOARD, MATCH = "telegram/-1001000000002", "whatsapp/120360000000000001%40g.us"
VOICE_KEY = f"discord/{CLUB}/{VOICE}"
MOVES = {
    "primary": lambda rows: _with(
        rows, "units", of={"friends": {"is_primary": False}, "club": {"is_primary": True}}),
    "home": lambda rows: _with(
        rows, "rooms", of={BOARD: {"is_home": False}, MATCH: {"is_home": True}}),
    "home for voice": lambda rows: _with(rows, "rooms", of={
        BOARD: {"is_home": False}, VOICE_KEY: {"is_home": True, "is_voice": False},
        DESK_KEY: {"is_voice": True}}),
    "label": lambda rows: _with(
        rows, "rooms", of={BOARD: {"label": "Match day"}, MATCH: {"label": "Board"}}),
    "music": lambda rows: _with(rows, "addresses", of={
        f"{CLUB}/{MUSIC}": {"use": "excluded"}, f"{CLUB}/{BOTS}": {"use": "music"}}),
}


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize("move", MOVES)
async def test_what_only_one_can_be_moves_in_one_change(engine, tmp_path, move, back):
    """Both ways, so that no order of the writes is the lucky one."""
    record = SqlRegistryRecord(engine)
    await bring(engine, file_policy(tmp_path))
    before = await record.read()
    after = MOVES[move](before)
    async with record.changing() as held:
        await held.write_registry(after, asked("there"))
    assert await record.read() == after
    if back:
        async with record.changing() as held:
            await held.write_registry(before, asked("back"))
        assert await record.read() == before


async def test_a_server_moves_to_another_unit_with_its_rooms(engine, tmp_path):
    record = SqlRegistryRecord(engine)
    await bring(engine, file_policy(tmp_path))

    def move(rows, *, voice_is_home=False):
        rooms = frozenset(
            replace(room, unit_key="lab-9") if room.space_key == f"discord/{CLUB}" else room
            for room in rows.rooms)
        moved = replace(rows, rooms=rooms)
        return _with(moved, "spaces", of={f"discord/{CLUB}": {"unit_key": "lab-9"}})

    # One of its rooms is called as a room there is, so it takes another name on the way.
    await change_registry(record, asked("called"), lambda rows: _with(
        rows, "rooms", of={DESK_KEY: {"label": "Bench talk", "unit_key": "club"}}))
    assert await change_registry(record, asked("moved"), lambda rows: _with(
        move(rows), "rooms", of={DESK_KEY: {"label": "Help"}}))
    rows = await record.read()
    assert {room.unit_key for room in rows.rooms if room.space_key == f"discord/{CLUB}"} == {
        "lab-9"}

    def alone(rows):
        return _with(rows, "spaces", of={f"discord/{CLUB}": {"unit_key": "friends"}})

    with pytest.raises(RegistryRefusedError, match="its server is in another unit"):
        await change_registry(record, asked("alone"), alone)
    assert await record.read() == rows


@pytest.mark.parametrize(("old", "new", "rule"), [
    ('tools = ["weather"]', 'tools = [" "]', "ck_tool_permit_tool_server"),
    ('label = "Club server"', 'label = " "', "ck_space_label"),
])
async def test_a_dry_run_refuses_what_writing_would(engine, clean_pg_url, tmp_path, capsys,
                                                    old, new, rule):
    file_policy(tmp_path, POLICY.replace(old, new))
    cfg = SimpleNamespace(policy_file=tmp_path / "policy.toml")
    for apply in (False, True):
        assert await run_import(cfg, clean_pg_url, apply=apply) == 1
        assert rule in capsys.readouterr().out
    async with engine.connect() as conn:
        assert await conn.scalar(HISTORY) == 0


async def test_the_databases_own_refusal_names_the_rule(engine, tmp_path):
    record = SqlRegistryRecord(engine)
    await bring(engine, file_policy(tmp_path))

    def second_home(rows):
        [other] = [room for room in rows.rooms if room.key == DESK_KEY]
        return replace(rows, rooms=rows.rooms - {other} | {replace(other, is_home=True)})

    with pytest.raises(RegistryRefusedError, match="room_one_home"):
        await change_registry(record, asked("second"), second_home)


async def test_the_commands_check_write_and_compare(engine, clean_pg_url, tmp_path, capsys):
    file_policy(tmp_path)
    cfg = SimpleNamespace(policy_file=tmp_path / "policy.toml")
    record = SqlRegistryRecord(engine)

    assert await run_import(cfg, clean_pg_url, apply=False) == 0
    assert "keep the ids of today's channels" in capsys.readouterr().out
    async with engine.connect() as conn:
        assert await conn.scalar(HISTORY) == 0
    assert (await record.read()).instance is None
    assert await run_compare(cfg, clean_pg_url) == 1
    assert await run_import(cfg, clean_pg_url, apply=True) == 0
    capsys.readouterr()
    assert await run_compare(cfg, clean_pg_url) == 0
    assert capsys.readouterr().out == "no difference\n"

    text = await asyncio.to_thread(cfg.policy_file.read_text)
    await asyncio.to_thread(cfg.policy_file.write_text, text.replace("Help desk", "Info desk"))
    assert await run_compare(cfg, clean_pg_url) == 1
    assert capsys.readouterr().out == (
        f"room {DESK_KEY}: label differs\ngroup_room {DESK_KEY} label: differs\n2 differences\n")
    assert await run_import(cfg, clean_pg_url, apply=True) == 1

    capsys.readouterr()
    await asyncio.to_thread(cfg.policy_file.write_text, text.replace("Help desk", "Voice desk"))
    assert await run_import(cfg, clean_pg_url, apply=True) == 1
    assert "Voice desk" not in capsys.readouterr().out


async def test_a_channel_called_as_another_room_blocks_no_other_change(engine, tmp_path):
    record = SqlRegistryRecord(engine)
    await bring(engine, file_policy(tmp_path))
    topic = f"{CLUB}/100000000000001003"
    await change_registry(record, asked("set"), lambda rows: _with(
        rows, "rooms", of={f"discord/{topic}": {"location": False}}))
    # What the platform calls it is written as it is seen, and asks nobody.
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE platform_address SET name = 'help desk' WHERE native_id = :id"), {"id": topic})

    assert await change_registry(record, asked("other"), lambda rows: _with(
        rows, "units", of={"club": {"name": "Klub"}}))
    with pytest.raises(RegistryRefusedError, match="one name in unit club"):
        await change_registry(record, asked("twice"), lambda rows: _with(
            rows, "rooms", of={VOICE_KEY: {"label": "HELP DESK"}}))


async def test_a_statement_on_a_server_of_given_channels_refuses_the_import(engine, tmp_path):
    parts = POLICY.split("[[conversations]]")
    text = "[[conversations]]".join(part for part in parts if f'guild = "{CLUB}"' not in part)
    file = file_policy(tmp_path, text)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON).values(person_id="ada"))
        await conn.execute(sa.insert(ACCESS_STATEMENT).values(
            subject_id="ada", action="view", resource_kind="space", resource_key=f"discord/{CLUB}",
            effect="deny", source="authored", operation_id="o"))
    with pytest.raises(RegistryRefusedError, match="which takes no new channels"):
        await bring(engine, file)


async def test_a_file_that_is_not_there_is_not_called_invalid(engine, clean_pg_url, tmp_path,
                                                              capsys):
    cfg = SimpleNamespace(policy_file=tmp_path / "policy.toml")
    for command in (run_import(cfg, clean_pg_url, apply=False), run_compare(cfg, clean_pg_url)):
        assert await command == 1
        said = capsys.readouterr().out
        assert "no policy.toml" in said and "not valid" not in said


BASE = """
INSERT INTO managed_operation (operation_id, kind, state, id)
  VALUES ('o', 'generated', 'complete', '{o}');
INSERT INTO resource (id, kind, slug, operation_id) VALUES ('{home}', 'instance', 'home', '{o}'),
  ('{u}', 'unit', 'u', '{o}'), ('{v}', 'unit', 'v', '{o}');
INSERT INTO resource (id, kind, operation_id) VALUES ('{club}', 'space', '{o}'),
  ('{lab}', 'space', '{o}'), ('{a}', 'room', '{o}'), ('{b}', 'room', '{o}'),
  ('{talk}', 'room', '{o}'), ('{den}', 'room', '{o}');
INSERT INTO unit (id, is_primary) VALUES ('{u}', true), ('{v}', false);
INSERT INTO space (id, unit_id, platform) VALUES ('{club}', '{u}', 'discord');
INSERT INTO room (id, unit_id, platform, label, location, ambient, is_home)
  VALUES ('{a}', '{u}', 'signal', 'A', false, false, true);
INSERT INTO room (id, unit_id, space_id, platform, is_voice)
  VALUES ('{talk}', '{u}', '{club}', 'discord', true);
INSERT INTO platform_address (platform, native_id, use, space_id)
  VALUES ('discord', '1', 'space', '{club}');
INSERT INTO platform_address (platform, native_id, use, room_id, is_main)
  VALUES ('discord', '1', 'room', '{talk}', true);
INSERT INTO platform_address (platform, native_id, use, room_id, is_main)
  VALUES ('signal', 'a', 'room', '{a}', true);
INSERT INTO platform_address (platform, native_id, use, space_id)
  VALUES ('discord', '1/9', 'music', '{club}');
"""
#: The ids of those rows, and one that is nobody's.
ID = {name: str(UUID(int=n)) for n, name in enumerate(
    ("o", "home", "u", "v", "club", "lab", "a", "b", "talk", "den", "none"), start=1)}
ROOM = "INSERT INTO room (id, unit_id, space_id, platform, label, location, ambient, is_home, "\
    "is_voice, note) VALUES "
ADDRESS = "INSERT INTO platform_address (platform, native_id, use, room_id, is_main, space_id) "\
    "VALUES "
PERMIT = "INSERT INTO tool_permit (resource_id, resource_kind, audience, tool_server, allowed, "\
    "operation_id) VALUES "
RESOURCE = "INSERT INTO resource (kind, slug, state, operation_id) VALUES "


@pytest.mark.parametrize(("wrong", "rule"), [
    (RESOURCE + "('instance', 'other', 'active', '{o}')", "resource_one_instance"),
    (RESOURCE + "('portal', 'x', 'active', '{o}')", "ck_resource_kind"),
    (RESOURCE + "('unit', ' x', 'active', '{o}')", "ck_resource_slug"),
    (RESOURCE + "('unit', '', 'active', '{o}')", "ck_resource_slug"),
    (RESOURCE + "('unit', NULL, 'active', '{o}')", "ck_resource_has_slug"),
    (RESOURCE + "('unit', 'u', 'active', '{o}')", "resource_kind_slug_key"),
    (RESOURCE + "('unit', 'x', 'gone', '{o}')", "ck_resource_state"),
    (RESOURCE + "('unit', 'x', 'waiting', '{o}')", "ck_resource_waiting"),
    (RESOURCE + "('room', NULL, 'waiting', '{o}')", "ck_resource_waits_for"),
    ("INSERT INTO resource (kind, state, waiting_since, waiting_for_id, operation_id) "
     "VALUES ('room', 'waiting', now(), '{none}', '{o}')", "resource_waiting_for_fkey"),
    ("UPDATE resource SET state = 'retired' WHERE kind = 'instance'", "ck_resource_instance"),
    (RESOURCE + "('unit', 'x', 'active', '{none}')", "resource_operation_fkey"),
    ("INSERT INTO unit (id) VALUES ('{b}')", "unit_resource_fkey"),
    ("UPDATE unit SET is_primary = true WHERE id = '{v}'", "unit_one_primary"),
    ("UPDATE unit SET name = ' '", "ck_unit_name"),
    ("DELETE FROM resource WHERE slug = 'u'", "unit_resource_fkey"),
    ("INSERT INTO space (id, unit_id, platform) VALUES ('{lab}', '{none}', 'discord')",
     "space_unit_fkey"),
    ("INSERT INTO space (id, unit_id, platform) VALUES ('{lab}', '{u}', 'matrix')",
     "chat_platform_check"),
    (ROOM + "('{b}', '{u}', NULL, 'signal', 'A', false, false, false, false, NULL)",
     "room_unit_label_key"),
    (ROOM + "('{b}', '{u}', NULL, 'signal', 'B', false, false, true, false, NULL)",
     "room_one_home"),
    (ROOM + "('{b}', '{u}', NULL, 'signal', 'B', NULL, false, false, false, NULL)",
     "ck_room_switches"),
    (ROOM + "('{b}', '{u}', NULL, 'signal', 'B', false, false, false, true, NULL)",
     "ck_room_voice"),
    (ROOM + "('{b}', '{u}', NULL, 'signal', 'B', false, false, false, false, "
     "repeat('x', 501))", "ck_room_note"),
    (ROOM + "('{den}', '{v}', '{club}', 'discord', 'B', NULL, NULL, false, false, NULL)",
     "room_space_fkey"),
    (ROOM + "('{den}', '{u}', '{club}', 'signal', 'B', NULL, NULL, false, false, NULL)",
     "room_space_fkey"),
    (ROOM + "('{den}', '{u}', '{club}', 'discord', 'B', NULL, NULL, false, true, NULL)",
     "room_one_voice"),
    (ADDRESS + "('signal', 'a', 'room', '{a}', false, NULL)", "platform_address_native_id_key"),
    (ADDRESS + "('discord', '1', 'excluded', NULL, false, '{club}')",
     "platform_address_native_id_key"),
    (ADDRESS + "('discord', '2', 'space', NULL, false, '{club}')", "address_one_space"),
    (ADDRESS + "('signal', 'c', 'room', '{a}', true, NULL)", "address_one_main"),
    (ADDRESS + "('signal', '', 'room', '{a}', false, NULL)", "ck_platform_address_native_id"),
    (ADDRESS + "('signal', 'c ', 'room', '{a}', false, NULL)", "ck_platform_address_native_id"),
    (ADDRESS + "('telegram', 'c', 'room', '{a}', false, NULL)", "platform_address_room_fkey"),
    (ADDRESS + "('signal', 'c', 'room', NULL, false, NULL)", "ck_platform_address_"),
    (ADDRESS + "('discord', '1/8', 'excluded', NULL, false, NULL)", "ck_platform_address_space"),
    (ADDRESS + "('discord', '1/8', 'excluded', NULL, true, '{club}')",
     "ck_platform_address_main"),
    (ADDRESS + "('discord', '1/8', 'music', NULL, false, '{club}')", "address_one_music"),
    (PERMIT + "('{none}', 'room', 'group', 'maps', true, '{o}')", "tool_permit_resource_fkey"),
    (PERMIT + "('{u}', 'room', 'group', 'maps', true, '{o}')", "tool_permit_resource_fkey"),
    (PERMIT + "('{a}', 'room', 'private', 'maps', true, '{o}')", "ck_tool_permit_place"),
    (PERMIT + "('{u}', 'unit', 'group', 'maps', true, '{o}')", "ck_tool_permit_place"),
])
async def test_the_tables_refuse_what_cannot_be(registry_base, wrong, rule):
    async with registry_base.connect() as conn:
        with pytest.raises(IntegrityError, match=rule):
            await conn.execute(sa.text(wrong.format(**ID)))
        await conn.rollback()


@pytest.fixture(scope="module")
def registry_url(pg_module_url):
    async def fill():
        made = create_sql_engine(pg_module_url)
        async with made.begin() as conn:
            for statement in BASE.format(**ID).split(";\n"):
                if statement.strip():
                    await conn.execute(sa.text(statement))
        await made.dispose()
    asyncio.run(fill())
    return pg_module_url


@pytest.fixture
async def registry_base(registry_url):
    made = create_sql_engine(registry_url)
    yield made
    await made.dispose()
