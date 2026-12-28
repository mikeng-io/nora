# ruff: noqa: S608 — every table and column name is written here, never read from input
"""What an erasing leaves alone: rows of another unit in a room that was both units' at different
times, the same id on another platform, words that only happen to be the unit's name. After it each
row of a neighbour is what it was, and what nobody can tell apart stays and is told."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.computer import computer_unit_scope
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import SqlUnitErasure
from nora.infra.sql.unit_places import Erasing
from nora.infra.sql.unit_tables import MADE
from nora.policy import bound_in
from tests.infra.unit_rows import GOING, LAST, NEXT, PERSON, everything, pg_template, sha

__all__ = ["pg_template"]

pytestmark = pytest.mark.asyncio

OURS, THEIRS, NOBODY = GOING.key, NEXT.key, None
#: The room moved from the one unit to the other at 5000; a message was said on both sides of it.
ROOM, BEFORE, AFTER = "moved-room", 1_000, 9_000
_NUMBERS = iter(range(1_000, 1_000_000))


class World:
    """The database of three units, and rows written into it by a copy of the made-up ones."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.erasure = SqlUnitErasure(engine, bound_in)

    async def add(self, table: str, **said: Any) -> dict[str, Any]:
        """A copy of the third unit's row of the table with these columns, and new keys."""
        number = next(_NUMBERS)
        async with self.engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
            keys = (await conn.execute(sa.text(
                "SELECT DISTINCT a.attname, t.typname FROM pg_index i JOIN pg_attribute a "
                "ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                "JOIN pg_type t ON t.oid = a.atttypid WHERE i.indisunique "
                f"AND i.indrelid = '{table}'::regclass AND a.attname <> ALL(ARRAY['unit', 'kind', "
                "'platform', 'conversation_id', 'scope_id', 'scope_kind'])"))).all()
            made = {name: f"00000000-0000-0000-0000-{number:012}" if kind == "uuid" else number
                    if kind in ("int4", "int8", "timestamptz") else str(number)
                    for name, kind in keys if kind not in ("timestamptz", "bool")}
            columns = ", ".join(await conn.scalars(sa.text(
                "SELECT quote_ident(attname) FROM pg_attribute WHERE attgenerated = '' "
                f"AND attnum > 0 AND NOT attisdropped AND attrelid = '{table}'::regclass")))
            row = await conn.scalar(sa.text(
                f"INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE SELECT {columns} FROM "
                f"jsonb_populate_record((SELECT t FROM {table} t ORDER BY t::text DESC LIMIT 1), "
                f"CAST(:said AS jsonb)) RETURNING to_jsonb({table}.*)"),
                {"said": json.dumps(made | said)})
        return dict(row)

    async def message(self, at: int, unit: str | None, room: str = ROOM, **said: Any) -> int:
        row = await self.add("messages", **{
            "ts": at, "unit": unit, "conversation_id": room, "media_json": None,
            "origin_room": f"signal:{room}", **said})
        return int(row["id"])

    async def moved(self) -> None:
        """A room that was this unit's and is another's now."""
        for at in (1_000, 2_000, 5_000):
            await self.message(at, OURS)
        for at in (6_000, 9_000, 10_000):
            await self.message(at, THEIRS)

    async def erase(self) -> Erasing:
        named = await self.erasure.names_of(OURS)
        counted = await self.erasure.count(named)
        erasing, gone = await self.erasure.begin(named), []
        assert await self.erasure.erase_rows(
            erasing, lambda table, rows: gone.append(0 if table in MADE else rows))
        gone.append(await self.erasure.drop_made(
            await self.erasure.files_alone(erasing), erasing))
        assert sum(gone) == sum(
            sum(rows) for table, rows in counted.items() if table not in MADE), "as counted before"
        assert await self.erasure.count(erasing) == {}
        return erasing

    async def has(self, table: str, row: dict[str, Any]) -> bool:
        async with self.engine.connect() as conn:
            return bool(await conn.scalar(sa.text(
                f"SELECT EXISTS (SELECT 1 FROM {table} t WHERE to_jsonb(t) = CAST(:row AS jsonb))"),
                {"row": json.dumps(row)}))

    async def run(self, *statements: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
            for statement in statements:
                await conn.execute(sa.text(statement))


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    yield World(engine)
    await engine.dispose()


def _day(ms: int) -> str:
    return f"1970-01-01T00:00:{ms / 1000:09.6f}+00:00"


#: A row that says only its room, or a unit in its own way: table, the columns that say when, and
#: what else it needs.
_BY_ROOM: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    ("reminders", {"created_at": _day}, {}),
    ("compute_jobs", {"created_at": _day}, {}),
    ("documents", {"recorded_at": _day}, {}),
    ("standing_revision", {"updated_at": int}, {}),
    ("room_roster", {"observed_at": _day}, {}),
    ("bridge_event", {"received_ms": int}, {"payload": {"message": "words"}}),
    ("bridge_work", {"created_at": _day}, {"event_id": None, "payload": {"n": 1}}),
    ("bridge_action", {"created_at": _day}, {
        "message_id": None, "request": {"target": {"kind": "group", "id": ROOM}, "text": "t"}}),
    ("tool_call_log", {"created_at": _day}, {"unit": None}),
    ("tag_trace", {"created_at": int}, {"unit": None}),
    ("language_observation", {"observed_at": int}, {"scope_id": "x"}),
    ("computer_tasks", {"created_at": _day}, {
        "scope": "x", "origin": {"platform": "signal", "conversation_id": ROOM}}),
    ("drafts", {"made_at": _day}, {
        "source_conversation_id": ROOM, "conversation_id": "elsewhere"}),
]


async def test_a_row_of_a_room_that_moved_is_of_whoever_had_the_room_then(world: World) -> None:
    await world.moved()
    rows: dict[str, list[dict[str, Any]]] = {}
    for table, times, more in _BY_ROOM:
        # Somebody looked again while the room was still this unit's.
        moments = (1_500, 9_500, 5_500, *((1_800,) if table == "room_roster" else ()))
        rows[table] = [await world.add(table, **{
            "conversation_id": ROOM, "platform": "signal",
            **{name: as_(ms) for name, as_ in times.items()}, **more}) for ms in moments]

    unsure = await world.erasure.unclear(await world.erasure.names_of(OURS))
    erasing = await world.erase()

    # Of the members, the list that was in force when the room moved may still hold there.
    assert unsure == {table: 2 if table == "room_roster" else 1 for table in rows}
    assert await world.erasure.unclear(erasing) == unsure
    for table, (own, *others) in rows.items():
        assert not await world.has(table, own), table
        assert [await world.has(table, row) for row in others] == [True] * len(others), table


@pytest.mark.parametrize("says", ["handoff", "ingest_ended"])
async def test_an_arrival_and_its_work_are_of_the_unit_that_they_say(
    world: World, says: str,
) -> None:
    await world.moved()
    rows = {}
    for unit, at in ((OURS, 9_500), (THEIRS, 1_500)):
        event = await world.add("bridge_event", conversation_id=ROOM, received_ms=at,
                                payload={says: {"unit": unit}})
        rows[unit] = [("bridge_event", event), (
            "bridge_work", await world.add("bridge_work", conversation_id=ROOM,
                                           event_id=event["id"], payload={"n": 1}))]

    await world.erase()

    for table, row in rows[OURS]:
        assert not await world.has(table, row), table
    for table, row in rows[THEIRS]:
        assert await world.has(table, row), table


async def test_a_room_that_moved_in_leaves_what_was_said_there_before(world: World) -> None:
    for at, unit in ((1_000, THEIRS), (2_000, THEIRS), (5_000, OURS), (6_000, OURS)):
        await world.message(at, unit)
    theirs = [await world.add("reminders", conversation_id=ROOM, created_at=_day(at))
              for at in (500, 1_500)]
    ours = [await world.add("reminders", conversation_id=ROOM, created_at=_day(at))
            for at in (5_500, 59_000)]

    assert await world.erasure.unclear(await world.erasure.names_of(OURS)) == {}
    await world.erase()

    assert [await world.has("reminders", row) for row in (*theirs, *ours)] == [
        True, True, False, False]


async def test_a_room_that_was_another_units_in_silence_is_known_from_the_settings(
    world: World,
) -> None:
    """Nobody wrote there meanwhile, so no message tells it; an earlier policy.toml does."""
    def says(unit: str) -> str:
        return (f'[[conversations]]\nplatform = "signal"\nid = "{ROOM}"\nunit = "{unit}"\n')

    await world.run("DELETE FROM config_revision", "DELETE FROM revision_blob")
    for number, (at, unit) in enumerate(((500, OURS), (3_000, THEIRS), (6_000, OURS)), 1):
        await world.run(
            f"INSERT INTO revision_blob (sha256, content, recorded_at) VALUES "
            f"('{sha(str(number))}', '{says(unit)}', now())",
            f"INSERT INTO config_revision OVERRIDING SYSTEM VALUE VALUES ({number}, 'policy.toml', "
            f"'p', '{sha(str(number))}', '{_day(at)}', 'h', now())")
    await world.message(1_000, OURS)
    await world.message(7_000, OURS)
    ours, silent = [await world.add("reminders", conversation_id=ROOM, created_at=_day(at))
                    for at in (2_999, 4_000)]

    erasing = await world.erasure.names_of(OURS)
    assert await world.erasure.unclear(erasing) == {}
    # The text in use stays, whatever it says; that it has the unit is told.
    assert erasing.revisions == (sha("1"),) and erasing.in_force
    await world.erase()

    assert not await world.has("reminders", ours)
    assert await world.has("reminders", silent)


async def test_what_the_registry_said_earlier_tells_whose_a_room_was(world: World) -> None:
    room = str(uuid4())
    await world.add("platform_address", native_id=ROOM, use="room", room_id=room, space_id=None)
    for unit, since, until in ((GOING.id, 1_000, 3_000), (NEXT.id, 3_000, 6_000)):
        image = json.dumps({"id": room, "unit_id": unit})
        await world.run(
            "INSERT INTO row_history (table_name, row_key, op, image, recorded_at, superseded_at) "
            f"VALUES ('room', '{{}}', 'update', '{image}', '{_day(since)}', '{_day(until)}')")
    ours, theirs = [await world.add("reminders", conversation_id=ROOM, created_at=_day(at))
                    for at in (2_000, 4_000)]

    await world.erase()

    assert not await world.has("reminders", ours)
    assert await world.has("reminders", theirs)


async def test_a_channel_left_out_is_of_the_unit_that_has_its_server(world: World) -> None:
    for unit in (GOING, NEXT):
        await world.add("platform_address", native_id=f"{unit.guild}/left-out", use="excluded",
                        platform="discord", room_id=None, space_id=unit.id)
    ours, theirs = [await world.add("reminders", conversation_id=f"{unit.guild}/left-out",
                                    platform="discord")
                    for unit in (GOING, NEXT)]

    await world.erase()

    assert not await world.has("reminders", ours)
    assert await world.has("reminders", theirs)


async def test_the_same_id_on_another_platform_is_another_room(world: World) -> None:
    """Rows that name the platform are told apart; one that does not stays, and is told."""
    chat = GOING.chat
    await world.message(1_000, THEIRS, chat, platform="telegram", origin_room=f"telegram:{chat}")
    theirs = [
        ("bridge_action", await world.add(
            "bridge_action", platform="telegram", message_id=None,
            request={"target": {"kind": "group", "id": chat}, "text": "t"})),
        ("reminders", await world.add("reminders", platform="telegram", conversation_id=chat)),
        ("computer_tasks", await world.add("computer_tasks", scope="x", origin={
            "platform": "telegram", "conversation_id": chat})),
        ("tag_trace", await world.add("tag_trace", platform="telegram", conversation_id=chat,
                                      unit=None)),
    ]
    either = await world.add("tool_call_log", conversation_id=chat, unit=None)
    ours = await world.add("reminders", platform="signal", conversation_id=chat)

    assert await world.erasure.unclear(await world.erasure.names_of(OURS)) == {"tool_call_log": 1}
    await world.erase()

    for table, row in theirs:
        assert await world.has(table, row), table
    assert await world.has("tool_call_log", either)
    assert not await world.has("reminders", ours)


async def test_words_that_are_only_spelled_as_the_unit_are_somebody_elses(world: World) -> None:
    def operation(snapshot: dict[str, Any], state: str = "pending") -> Any:
        return world.add("managed_operation", kind="k", snapshot=snapshot, state=state)

    said = {"scope": {"kind": "unit", "id": THEIRS}, "person_id": OURS, "action": OURS}
    kept = [
        ("managed_operation", await operation(said)),
        ("managed_operation", await operation({"members": [OURS], "state": OURS})),
        ("managed_operation", await operation(
            {"subject": {"kind": "identity", "id": OURS}, "scope": {"id": OURS}})),
        # What somebody wrote is not where it went.
        ("bridge_action", await world.add(
            "bridge_action", message_id=None, request={
                "target": {"kind": "group", "id": NEXT.chat}, "text": GOING.chat})),
        ("computer_tasks", await world.add(
            "computer_tasks", scope="x", origin={"note": GOING.chat, "platform": "signal",
                                                 "conversation_id": NEXT.chat})),
        ("setting", await world.add("setting", text_value=OURS)),
        ("instagram_summons", await world.add("instagram_summons", message_id="11")),
    ]
    text = f'[[conversations]]\nplatform = "signal"\nid = "x"\nunit = "{THEIRS}"\nlabel = "{OURS}"'
    blob = await world.add("revision_blob", sha256=sha("label"), content=text)
    await world.add("config_revision", content_sha256=sha("label"), file="policy.toml",
                    loaded_at=_day(1))
    ours = await operation({"resources": [{"kind": "unit", "id": OURS}]})

    await world.erase()

    for table, row in [*kept, ("revision_blob", blob)]:
        assert await world.has(table, row), (table, row)
    assert not await world.has("managed_operation", ours)


async def test_a_key_that_adds_a_person_or_a_source_is_of_the_unit_it_begins_with(
    world: World,
) -> None:
    def keys(unit: str) -> list[str]:
        return [unit, f"{unit}#nora", f"{unit}#character:{OURS}", f"{unit}#character:a\x1fsocial",
                f"{unit}\x1fmessage"]

    rows = {unit: [(table, await world.add(table, scope_id=key)) for key in keys(unit)
                   for table in ("consolidation_watermark", "dream_schedule_state")]
            for unit in (OURS, THEIRS)}
    # Nobody's: it only begins as the unit does.
    other = await world.add("consolidation_watermark", scope_id=f"{OURS}s")

    await world.erase()

    for unit, there in ((OURS, False), (THEIRS, True)):
        for table, row in rows[unit]:
            assert await world.has(table, row) is there, row["scope_id"]
    assert await world.has("consolidation_watermark", other)


async def test_a_link_of_two_accounts_keeps_all_but_the_units_scope(world: World) -> None:
    supports = {f"unit:{OURS}": ["a"], f"unit:{THEIRS}": ["b"], f"person:{OURS}": ["c"]}
    row = await world.add("managed_operation", kind="link", state="pending", snapshot={
        "survivor": OURS, "supports": supports})

    await world.erase()

    row["snapshot"]["supports"].pop(f"unit:{OURS}")
    assert await world.has("managed_operation", row)


async def test_what_hangs_on_a_message_goes_with_it_and_its_versions_do_too(world: World) -> None:
    """Before the unit was written on each of them, only the message said whose they are."""
    bare = {"unit": None, "origin_room": None}
    ids = {unit: await world.message(1_000, unit, f"room-of-{unit}") for unit in (OURS, THEIRS)}
    rows = {unit: [(table, await world.add(table, message_id=number, **bare)) for table in (
        "message_edit", "message_reaction", "message_delete", "media_item")]
            for unit, number in ids.items()}
    for table, row in [*rows[OURS], *rows[THEIRS]]:
        await world.run(
            "INSERT INTO row_history (table_name, row_key, op, image, recorded_at) VALUES "
            f"('{table}', '{{\"id\": {next(_NUMBERS)}}}', 'insert', '{json.dumps(row)}', now())")
    counted = await world.erasure.count(await world.erasure.names_of(OURS))
    assert {table: counted[table] for table, _ in rows[OURS]} == {
        table: (2, 3) for table, _ in rows[OURS]}

    await world.erase()

    versions = [json.loads(row)["image"] for row in (await everything(world.engine))["row_history"]]
    for unit, there in ((OURS, False), (THEIRS, True)):
        for table, row in rows[unit]:
            assert await world.has(table, row) is there, (unit, table)
            assert (row in versions) is there, (unit, table)


async def test_another_units_reading_is_not_retired_with_the_messages_it_read(
    world: World,
) -> None:
    await world.moved()
    said = await world.message(1_200, OURS)
    reading = await world.add(
        "extraction", unit=THEIRS, origin_room=f"signal:{ROOM}", created_at=_day(9_100),
        source_ids=[1], context_ids=[said], state="built", retired_at=None)
    trace = await world.add("tag_trace", unit=THEIRS, conversation_id=ROOM, created_at=9_100)

    erasing = await world.erase()

    assert await world.has("extraction", reading) and await world.has("tag_trace", trace)
    # They may repeat what was said there while the room was this unit's.
    assert erasing.echoes == {"extraction": 1, "tag_trace": 1}


async def test_a_picture_that_a_neighbour_has_stays_with_all_that_was_made_of_it(
    world: World,
) -> None:
    both, small, alone = sha("both"), sha("small"), sha("alone")
    await world.message(1_000, OURS, "one", media_json=json.dumps(
        [{"sha256": both}, {"sha256": alone}]))
    await world.message(1_000, THEIRS, "two", media_json=json.dumps([{"sha256": both}]))
    made = [("media_objects", await world.add("media_objects", sha256=both)),
            ("small_copy", await world.add("small_copy", original_sha256=both, small_sha256=small,
                                           state="kept"))]
    gone = await world.add("media_objects", sha256=alone)

    erasing = await world.erasure.names_of(OURS)
    before = await world.erasure.files_alone(erasing)
    assert alone in before and not {both, small} & before
    after = await world.erase()

    assert await world.erasure.files_alone(after) == before
    for table, row in made:
        assert await world.has(table, row), table
    assert not await world.has("media_objects", gone)


async def test_a_persons_private_chat_is_theirs_but_for_what_says_the_unit(world: World) -> None:
    await world.message(1_000, OURS, "private", conversation_type="dm")
    # A reaction there says the unit as well; the chat is no room of the unit for that.
    await world.add("platform_observation", unit=OURS, conversation_id="private")
    reminder = await world.add("reminders", conversation_id="private", created_at=_day(1_000))

    erasing = await world.erase()

    assert await world.has("reminders", reminder)
    assert await world.erasure.unclear(erasing) == {}


async def test_a_right_in_a_room_is_of_whoever_has_the_room_now(world: World) -> None:
    await world.moved()
    place = (await world.add("room", unit_id=NEXT.id))["id"]
    await world.add("platform_address", native_id=ROOM, use="room", room_id=place, space_id=None)
    room = {"resource_kind": "group_room", "resource_key": f"signal/{ROOM}"}
    member = {"scope_kind": "room", "scope_id": f"signal/{ROOM}"}
    rows = [("access_statement", await world.add(
                "access_statement", created_at=_day(1_500), action="view",
                effect="allow", **room)),
            ("tool_permit", await world.add("tool_permit", resource_id=place)),
            ("managed_membership", await world.add(
                "managed_membership", created_at=_day(9_500), **member))]
    await world.run("UPDATE messages SET ts = 9e12 WHERE ts = 10000")
    # A room of the unit alone, which the registry has no longer.
    await world.message(1_000, OURS, "let-go")
    ours = await world.add("access_statement", action="view", effect="allow", **{
        **room, "resource_key": "signal/let-go"})

    await world.erase()

    assert not await world.has("access_statement", ours)
    for table, row in rows:
        assert await world.has(table, row), table


async def test_the_whole_settings_files_that_stay_and_name_the_unit_are_told(world: World) -> None:
    said = f'[units."{OURS}"]\ntitle = "x"\n'
    texts = {"config.toml": said, "identity.toml": f'home = "{GOING.chat}"\n',
             "none": f'home = "{NEXT.chat}"\n# {OURS}\n', "broken": f'home = "{OURS}'}
    for name, text in texts.items():
        await world.add("revision_blob", sha256=sha(name), content=text)
        await world.add("config_revision", content_sha256=sha(name), loaded_at=_day(1),
                        file="identity.toml" if name != "config.toml" else name)
    taken = [await world.add("managed_operation", kind="k", snapshot={"sources": sources})
             for sources in ({"identity_toml": said, "policy_toml": ""}, {"policy_toml": said},
                             {"policy_toml": "", "identity_toml": ""}, "none")]

    erasing = await world.erase()

    assert erasing.echoes == {"revision_blob": 3, "managed_operation": 2}
    for row in taken:
        assert await world.has("managed_operation", row)


async def test_an_entry_of_the_audit_log_goes_only_where_it_is_the_units(world: World) -> None:
    room = (await world.add("room", unit_id=GOING.id))["id"]

    async def entry(unit: str | None, *targets: str, **said: Any) -> tuple[dict, list[dict]]:
        made = f"01900000-0000-7000-8000-{next(_NUMBERS):012}"
        row = await world.add("audit_log", id=made, unit_id=unit, **{
            "room_id": None, "actor": "service", "unplaced": False, **said})
        return row, [await world.add("audit_log_target", entry_id=made, position=at, type="room",
                                     name=None, object_id=None, person_id=None, resource_id=one)
                     for at, one in enumerate(targets, 1)]

    gone = [await entry(GOING.id, NEXT.id), await entry(None, room), await entry(None, GOING.id)]
    # The room was the other unit's when that was done there.
    in_room, _ = await entry(NEXT.id, room_id=room)
    about, (ours, theirs) = await entry(NEXT.id, room, NEXT.id)
    both, (one_ours, one_theirs) = await entry(None, GOING.id, LAST.id)
    unknown, _ = await entry(None, unplaced=True)
    unnamed, _ = await entry(None)
    assert await world.erasure.unclear(await world.erasure.names_of(OURS)) == {"audit_log": 1}

    erasing = await world.erase()

    for row, targets in gone:
        assert not await world.has("audit_log", row)
        for target in targets:
            assert not await world.has("audit_log_target", target)
    for row in ({**in_room, "room_id": None}, about, both, unknown, unnamed):
        assert await world.has("audit_log", row)
    assert [await world.has("audit_log_target", one)
            for one in (ours, theirs, one_ours, one_theirs)] == [False, True, False, True]
    assert await world.erasure.unclear(erasing) == {"audit_log": 1}


async def test_a_person_of_two_units_loses_nothing_in_the_other(world: World) -> None:
    """Everybody is in each unit, and is called as the one that goes is."""
    before = await everything(world.engine)
    kept = {table: [row for row in rows if not GOING.in_row(row)] for table, rows in before.items()}
    # Numbers alone, which say of no unit whose they are.
    del kept["presence_corridor_speed"]
    assert sum(f'"{PERSON}"' in row for rows in kept.values() for row in rows) > 50

    await world.erase()

    after = await everything(world.engine)
    for table, rows in kept.items():
        assert not set(rows) - set(after[table]), table


#: Tables that refuse every deletion, and each way in which a row there is the unit's.
_REFUSING: dict[str, list[dict[str, Any]]] = {
    "nora_act": [{"unit": OURS}, {"unit": None, "origin_room": f"signal:{GOING.chat}"}],
    "nora_act_outcome": [
        {"unit": OURS}, {"unit": None, "origin_room": f"signal:{GOING.chat}", "act_id": "x"},
        {"unit": None, "origin_room": None, "act_id": GOING.words}],
    "nora_pass_output": [{"unit": OURS}, {"unit": None, "origin_room": f"signal:{GOING.chat}"}],
    "graph_replay_receipt": [{"unit": OURS}],
    "computer_events": [
        {"unit": OURS}, {"unit": None, "scope": computer_unit_scope(OURS)},
        {"unit": None, "scope": "x", "platform": "signal", "conversation_id": GOING.chat}],
    "computer_exports": [
        {"scope": computer_unit_scope(OURS)},
        {"scope": "x", "platform": "signal", "conversation_id": GOING.chat}],
}


async def test_what_refuses_every_deletion_lets_each_row_of_the_unit_go(world: World) -> None:
    async with world.engine.connect() as conn:
        refusing = set(await conn.scalars(sa.text(
            "SELECT DISTINCT t.tgrelid::regclass::text FROM pg_trigger t "
            "JOIN pg_proc p ON p.oid = t.tgfoid WHERE NOT t.tgisinternal AND (t.tgtype & 8) = 8 "
            "AND (t.tgtype & 2) = 2 AND p.prosrc LIKE '%RAISE EXCEPTION%'")))
    # No unit's row is ever in the first, and of the second none is deleted.
    assert refusing == {*_REFUSING, "credential_event", "managed_operation"}
    rows = [(table, await world.add(table, **said))
            for table, ways in _REFUSING.items() for said in ways]

    await world.erase()

    for table, row in rows:
        assert not await world.has(table, row), (table, row)


@pytest.mark.parametrize("by", ["registry", "policy", "message"])
async def test_a_server_in_which_another_unit_has_or_had_a_room_is_named(
    world: World, by: str,
) -> None:
    server = "200000000000000001"
    await world.message(1_000, OURS, f"{server}/ours", platform="discord")
    if by == "registry":
        room = (await world.add("room", unit_id=NEXT.id))["id"]
        await world.add("platform_address", platform="discord", native_id=f"{server}/theirs",
                        use="room", room_id=room, space_id=None)
    elif by == "message":
        await world.message(9_000, THEIRS, f"{server}/theirs", platform="discord")
    else:
        await world.add("revision_blob", sha256=sha("both"), content=(
            f'[[conversations]]\nplatform = "discord"\nid = "{server}/theirs"\n'
            f'unit = "{THEIRS}"\n'))
        await world.add("config_revision", content_sha256=sha("both"), file="policy.toml",
                        loaded_at=_day(1))
    rows = [(table, await world.add(table, guild_id=server)) for table in (
        "music_queue", "music_session", "resource_channel_observation",
        "resource_channel_listing")]

    erasing = await world.erasure.names_of(OURS)
    assert erasing.split == (server,)
    assert server not in erasing.guilds
    await world.erase()

    # Whoever goes past the refusal still takes nothing of the server.
    for table, row in rows:
        assert await world.has(table, row), table


async def test_a_server_of_the_unit_alone_goes_with_channels_that_nothing_placed(
    world: World,
) -> None:
    server = "200000000000000001"
    await world.message(1_000, OURS, f"{server}/ours", platform="discord")
    await world.message(1_000, NOBODY, f"{server}/unplaced", platform="discord")
    rows = [("music_queue", await world.add("music_queue", guild_id=server)),
            ("reminders", await world.add("reminders", platform="discord",
                                          conversation_id=f"{server}/unplaced"))]

    erasing = await world.erase()

    assert erasing.split == () and server in erasing.guilds
    for table, row in rows:
        assert not await world.has(table, row), table
