# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""Erasing a unit takes every row of it and none of another's."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql import unit_erasure
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import ErasingElsewhereError, SqlUnitErasure
from nora.infra.sql.unit_tables import ERASED, LOOSENED, MADE
from nora.policy import bound_in
from tests.infra.unit_rows import GOING, LAST, NEXT, everything, pg_template, put_rules_back

__all__ = ["pg_template"]

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    made = create_sql_engine(clean_pg_url)
    yield made
    await made.dispose()


async def _erase(engine: AsyncEngine, unit: str = GOING.key) -> dict[str, int]:
    erasure, gone = SqlUnitErasure(engine, bound_in), {}
    erasing = await erasure.names_of(unit)
    counted = None if erasing.begun else await erasure.count(erasing)
    erasing = await erasure.begin(erasing)

    def told(table: str, rows: int) -> None:
        gone[table] = gone.get(table, 0) + rows

    assert await erasure.erase_rows(erasing, told)
    await erasure.drop_made(await erasure.files_alone(erasing), erasing)
    assert await erasure.count(erasing) == {}
    erased = await erasure.finish(erasing, "erase:one")
    if counted is not None:
        # What it said before is what went.
        assert erased == sum(sum(rows) for table, rows in counted.items() if table not in MADE)
    return gone


async def test_nothing_of_the_unit_is_left_and_nothing_of_the_others_is_touched(engine) -> None:
    before = await everything(engine)
    held = {table for table, rows in before.items()
            if any(GOING.in_row(row) for row in rows)}
    # Its rows are numbers alone.
    assert {*ERASED, *LOOSENED} - held == {"presence_corridor_speed"}
    await put_rules_back(engine)

    await _erase(engine)

    after = await everything(engine)
    left = [row for rows in after.values() for row in rows if GOING.in_row(row)]
    # The record that it was erased, and the version of that.
    assert len(left) == 2 and all('"erase_unit"' in row for row in left), left
    # A room's address and a server's.
    assert {table: len(after[table]) for table in ERASED if len(after[table]) != 2} == {
        "platform_address": 4}
    # Of those rows that name several units, one that named this one alone goes whole.
    assert [len(after[table]) for table in ("activity_head", "social_perception")] == [2, 2]
    for other in (NEXT, LAST):
        for table, rows in before.items():
            own = [row for row in rows if other.in_row(row)]
            assert [row for row in after[table] if other.in_row(row)] == own, table
    for table in before.keys() - {*ERASED, *LOOSENED, "row_history"}:
        assert after[table] == before[table], table


async def _run(engine: AsyncEngine, *statements: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        for statement in statements:
            await conn.execute(sa.text(statement))


async def _values(engine: AsyncEngine, query: str) -> list:
    async with engine.connect() as conn:
        return list(await conn.scalars(sa.text(query)))


async def test_a_row_of_several_units_stays_and_no_longer_names_this_one(engine) -> None:
    both = "ARRAY['wedding-2', 'wedding']"
    await _run(
        engine, f"UPDATE activity_head SET units = {both} WHERE units = ARRAY['wedding-2']",
        f"UPDATE social_perception SET units = {both} WHERE units = ARRAY['wedding-2']",
        f"UPDATE source_health SET units = {both}, "
        "registrations = '{\"wedding\": \"1\", \"wedding-2\": \"2\"}' "
        "WHERE units = ARRAY['wedding-2']")

    await _erase(engine)

    for table in ("activity_head", "social_perception", "source_health"):
        units = await _values(engine, f"SELECT units::text FROM {table} ORDER BY 1")
        assert units == [*(["{}"] if table == "source_health" else []), "{last}", "{wedding-2}"]
    assert await _values(
        engine, "SELECT registrations FROM source_health WHERE units = ARRAY['wedding-2']",
    ) == [{"wedding-2": "2"}]
    # What its calls cost is still in the sums.
    assert await _values(engine, "SELECT count(*) FROM model_call") == [3]
    left = json.loads((await _values(
        engine, "SELECT to_jsonb(c)::text FROM model_call c WHERE unit_key IS NULL"))[0])
    assert {name for name, value in left.items() if value is None} == {
        "unit_key", "pass_id", "trace_id", "occasion", "woken_by", "taken_up_by"}


@pytest.mark.parametrize("part", ["loosen", "erase_rows"])
async def test_a_rule_that_refuses_a_change_stops_it_while_every_row_is_there(
    engine, part: str,
) -> None:
    await _run(engine, "ALTER TABLE model_call ADD CHECK (unit_key IS NOT NULL) NOT VALID")
    before = await everything(engine)
    erasure = SqlUnitErasure(engine, bound_in)
    erasing = await erasure.begin(await erasure.names_of(GOING.key))
    with pytest.raises(sa.exc.IntegrityError):
        await getattr(erasure, part)(erasing, lambda *_: None)
    after = await everything(engine)
    assert {table for table in before if before[table] != after[table]} <= {
        *LOOSENED, "unit_erasure", "row_history"}


async def test_what_the_database_keeps_with_other_rows_is_in_no_sum(engine) -> None:
    """Nobody's row stands behind this one, so nothing takes it away before the erasing does."""
    await _run(engine, "INSERT INTO graph_search SELECT (jsonb_populate_record(s, "
                       "jsonb_build_object('graph_id', 'alone', 'id', 'alone'))).* "
                       "FROM graph_search s WHERE unit = 'wedding'")
    assert (await _erase(engine))["graph_search"] > 0


async def test_a_room_that_an_entry_names_goes_only_in_an_erasing(engine) -> None:
    await _run(engine, f"UPDATE room SET unit_id = '{NEXT.id}' WHERE id = '{LAST.id}'",
               "DELETE FROM platform_address", "DELETE FROM tool_permit")
    going = f"DELETE FROM room WHERE id = '{LAST.id}'"
    mark = "SELECT set_config('nora.erasing_unit', 'wedding-2', true)"
    for first in ("SELECT 1", mark):
        async with engine.connect() as conn:
            await conn.execute(sa.text(first))
            with pytest.raises(sa.exc.DBAPIError, match="what happened is not written again"):
                await conn.execute(sa.text(going))
    erasure = SqlUnitErasure(engine, bound_in)
    await erasure.begin(await erasure.names_of(NEXT.key))
    async with engine.begin() as conn:
        await conn.execute(sa.text(mark))
        await conn.execute(sa.text(going))
    assert await _values(engine, f"SELECT unit_id::text || coalesce(room_id::text, '') "
                                 f"FROM audit_log WHERE id = '{LAST.entry}'") == [LAST.id]


async def test_a_name_that_is_spelled_as_the_key_is_somebody_elses(engine) -> None:
    said = '{"scope": {"id": "wedding-2", "kind": "unit"}, "nickname": "wedding"}'
    await _run(engine, f"UPDATE managed_operation SET snapshot = '{said}' "
                       "WHERE operation_id = 'operation-22'")

    await _erase(engine)

    kept = await _values(
        engine, "SELECT snapshot FROM managed_operation WHERE kind <> 'erase_unit' "
        "ORDER BY operation_id")
    assert kept[0] == {}
    assert kept[1] == {"scope": {"id": "wedding-2", "kind": "unit"}, "nickname": "wedding"}
    assert len(kept) == 3


@pytest.mark.parametrize("shared", [False, True])
async def test_a_message_without_a_unit_goes_only_from_a_room_that_is_the_units_alone(
    engine, shared: bool,
) -> None:
    copy = ("INSERT INTO messages SELECT (jsonb_populate_record(m, jsonb_build_object("
            "'id', {id}, 'unit', {unit}, 'graph_id', {id}::text, 'replaces', NULL))).* "
            "FROM messages m WHERE id = 11")
    await _run(engine, copy.format(id=1, unit="NULL"),
               *([copy.format(id=2, unit="'wedding-2'")] if shared else []))

    await _erase(engine)

    assert await _values(engine, "SELECT id FROM messages ORDER BY id") == (
        [1, 2, 22, 33] if shared else [22, 33])


async def test_what_is_append_only_goes_only_in_an_erasing_of_its_own_unit(engine) -> None:
    erasure = SqlUnitErasure(engine, bound_in)
    mark = "SELECT set_config('nora.erasing_unit', 'wedding', true)"
    refused = [
        # Nobody has begun one.
        (mark, "DELETE FROM nora_act WHERE unit = 'wedding'"),
    ]
    once_begun = [
        ("SELECT 1", "DELETE FROM nora_act WHERE unit = 'wedding'"),
        *((mark, f"DELETE FROM {table} WHERE unit = 'wedding-2'") for table in (
            "nora_act", "nora_pass_output", "graph_replay_receipt",
            "computer_events")),
        (mark, f"DELETE FROM nora_act_outcome WHERE act_id = '{NEXT.words}'"),
        (mark, "DELETE FROM computer_exports WHERE conversation_id = 'chat-wedding-2.'"),
        (mark, "UPDATE nora_act SET unit = 'wedding-2' WHERE unit = 'wedding'"),
        (mark, "UPDATE computer_events SET tool = 'x' WHERE unit = 'wedding'"),
        ("SELECT set_config('nora.erasing_unit', 'wedding-2', true)",
         "DELETE FROM nora_act WHERE unit = 'wedding-2'"),
        (f"{mark}; SET LOCAL ROLE a_process", "DELETE FROM nora_act WHERE unit = 'wedding'"),
    ]
    async with engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM tool_call_log"))
        await conn.execute(sa.text(
            "DO $$ BEGIN IF to_regrole('a_process') IS NULL THEN CREATE ROLE a_process; END IF; "
            "END $$"))
        await conn.execute(sa.text(
            "GRANT SELECT, DELETE ON nora_act, unit_erasure TO a_process"))
    for attempts in (refused, once_begun):
        for first, then in attempts:
            async with engine.connect() as conn:
                for one in first.split("; "):
                    await conn.execute(sa.text(one))
                with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                    await conn.execute(sa.text(then))
        await erasure.begin(await erasure.names_of("wedding"))


async def test_a_process_cannot_give_itself_the_right_with_a_table_of_its_own(engine) -> None:
    async with engine.connect() as conn:
        for statement in (
            "DO $$ BEGIN IF to_regrole('a_process') IS NULL THEN CREATE ROLE a_process; END IF; "
            "END $$", "GRANT SELECT, DELETE ON nora_act, unit_erasure TO a_process",
            "SET LOCAL ROLE a_process",
            "CREATE TEMP TABLE unit_erasure (slug text, names text[])",
            "INSERT INTO pg_temp.unit_erasure VALUES ('wedding', '{}')",
            "SELECT set_config('nora.erasing_unit', 'wedding', true)",
        ):
            await conn.execute(sa.text(statement))
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            await conn.execute(sa.text("DELETE FROM nora_act WHERE unit = 'wedding'"))


@pytest.mark.parametrize("own_login", [False, True])
async def test_only_the_erasing_leaves_readings_of_a_deleted_message_as_they_are(
    engine, own_login: bool,
) -> None:
    """A process that says it erases is none: what was read from a message goes when it goes."""
    erasure = SqlUnitErasure(engine, bound_in)
    await erasure.begin(await erasure.names_of("wedding"))
    await _run(engine, "UPDATE extraction SET state = 'built', source_ids = '{11}' WHERE id = 22")
    async with engine.begin() as conn:
        for statement in (
            "DO $$ BEGIN IF to_regrole('a_process') IS NULL THEN CREATE ROLE a_process; END IF; "
            "END $$", "GRANT SELECT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO a_process",
            "SELECT set_config('nora.erasing_unit', 'wedding', true)",
            *(["SET LOCAL ROLE a_process"] if own_login else []),
        ):
            await conn.execute(sa.text(statement))
        await conn.execute(sa.text("DELETE FROM bridge_action WHERE message_id = 11"))
        await conn.execute(sa.text("DELETE FROM messages WHERE id = 11"))
    assert await _values(engine, "SELECT state FROM extraction WHERE id = 22") == [
        "retired" if own_login else "built"]


async def test_a_run_that_was_stopped_goes_on_where_it_was(engine) -> None:
    erasure = SqlUnitErasure(engine, bound_in)
    first = await erasure.begin(await erasure.names_of("wedding"))

    class Stopped(Exception):
        pass

    def stop(table: str, rows: int) -> None:
        # Nothing tells any more which room was the unit's.
        if table == "messages":
            raise Stopped

    with pytest.raises(Stopped):
        await erasure.erase_rows(first, stop)
    assert await _values(engine, "SELECT id FROM messages") == [22, 33]

    again = await erasure.names_of("wedding")
    assert (again.rooms, again.hashes) == (first.rooms, first.hashes)
    assert again.begun
    await _erase(engine)
    assert await _values(engine, "SELECT (snapshot->>'rows')::int > 0 FROM managed_operation "
                                 "WHERE kind = 'erase_unit'") == [True]
    assert await _values(engine, "SELECT count(*) FROM unit_erasure") == [0]


async def test_a_stopped_run_sees_that_another_unit_was_given_its_room(engine) -> None:
    erasure = SqlUnitErasure(engine, bound_in)
    await erasure.begin(await erasure.names_of("wedding"))
    assert (await erasure.names_of("wedding")).taken == 0
    await _run(engine, f"UPDATE room SET unit_id = '{NEXT.id}' WHERE unit_id = '{GOING.id}'")
    assert (await erasure.names_of("wedding")).taken > 0
    await _run(engine, f"UPDATE room SET unit_id = '{GOING.id}' WHERE id = '{GOING.id}'",
               "UPDATE messages SET unit = 'wedding-2' WHERE unit = 'wedding'")
    assert (await erasure.names_of("wedding")).taken == 1


async def test_rows_that_point_at_each_other_go_together_however_many(engine, monkeypatch) -> None:
    one, two = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"
    copy = ("INSERT INTO note SELECT (jsonb_populate_record(n, jsonb_build_object('id', '{}', "
            "'replaced_by', '{}'))).* FROM note n WHERE unit = 'wedding' AND id::text > '0001'")
    await _run(engine, copy.format(one, two), copy.format(two, one))
    monkeypatch.setattr(unit_erasure, "_FOUND", 1)
    monkeypatch.setattr(unit_erasure, "_BATCH", 1)

    await _erase(engine)

    assert await _values(engine, "SELECT unit FROM note ORDER BY unit") == ["last", "wedding-2"]


async def test_the_erasing_writes_no_version_of_what_it_erases(engine) -> None:
    # Counted by the numbers given out, for a version that was written and erased again is one too.
    given = "SELECT last_value FROM pg_sequences WHERE sequencename = 'row_history_id_seq'"
    before = (await _values(engine, given))[0]

    await _erase(engine)

    # What was loosened, and the record of the erasing.
    assert (await _values(engine, given))[0] - before == 2


async def test_an_open_stay_goes_on_from_the_copies_of_a_persons_other_units(engine) -> None:
    row = ("INSERT INTO presence_fixes (id, circle_id, person_id, ts, lat, lng, recorded_at, unit, "
           "wire_state) VALUES ({}, 'c', 'p', {}, 1, 1, 1, '{}', 'ok')")
    await _run(
        engine, "DELETE FROM presence_fixes", *(row.format(*fix) for fix in (
            (101, 1, "wedding"), (102, 1, "wedding-2"), (103, 1, "last"), (104, 2, "wedding"),
            (105, 3, "wedding-2"), (106, 4, "wedding"), (107, 4, "last"))),
        "UPDATE rollup_fold_state SET window_fix_ids = ARRAY[101, 104, 105, 106]")

    await _erase(engine)

    assert await _values(engine, "SELECT window_fix_ids FROM rollup_fold_state") == [
        [102, 105, 107]]


async def test_only_one_run_at_a_time(engine) -> None:
    erasure = SqlUnitErasure(engine, bound_in)
    async with erasure.run_alone():
        with pytest.raises(ErasingElsewhereError):
            async with SqlUnitErasure(engine, bound_in).run_alone():
                pass
    async with erasure.run_alone():
        pass


async def test_an_index_that_only_the_erasing_needs_goes_with_it(engine) -> None:
    # Enough observations that reading them all for each message would take seconds.
    await _run(
        engine, "INSERT INTO platform_observation SELECT (jsonb_populate_record(o, "
        "jsonb_build_object('id', g, 'event_id', g, 'source_digest', g, 'graph_id', g, "
        "'replaces', NULL))).* "
        "FROM platform_observation o, generate_series(100, 3000) g WHERE id = 22")
    async with engine.connect() as conn:
        await (await conn.execution_options(isolation_level="AUTOCOMMIT")).execute(
            sa.text("ANALYZE platform_observation"))
    built = "SELECT relname FROM pg_class WHERE starts_with(relname, 'erasing_') ORDER BY 1"
    erasure = SqlUnitErasure(engine, bound_in)

    assert await erasure.quicken() == 2
    assert await _values(engine, built) == [
        "erasing_platform_observation_delivered_message_id",
        "erasing_platform_observation_target_message_id"]
    assert await erasure.quicken() == 0, "a run that goes on finds them"
    await erasure.settle()
    assert await _values(engine, built) == []
