"""0225_instance: what stood on the one workspace stands on the instance, and nothing widens."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.config import load
from nora.infra.sql.engine import DatabaseRefusedError, create_sql_engine
from nora.infra.sql.history import as_of
from nora.infra.sql.migrations.to_instance import CHECKS
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    database_use_from_env,
    run_migrations,
    start_database,
    waits_for_policy,
)
from nora.infra.sql.snapshot_at import _insert_sql, _target_columns
from nora.infra.sql.statement_changes import changes_of
from nora.infra.sql.statement_reads import Place, SubjectsWhere
from tests.infra.test_revise_command import _nora
from tests.test_main import env as env

_REVISION, _BEFORE = next(
    (step.revision, str(step.down_revision))
    for step in ScriptDirectory.from_config(alembic_config("postgresql://")).walk_revisions()
    if step.revision.endswith("_instance"))
_TABLES = ("access_statement", "managed_scoped_name", "managed_membership",
           "managed_membership_support", "managed_observation")
_ACTIONS = ("speak", "view")


@pytest.fixture
def before(clean_pg_url: str) -> Any:
    """A database of the release before, with one person."""
    run_migrations(clean_pg_url)
    command.downgrade(alembic_config(clean_pg_url), _BEFORE)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO managed_person (person_id) VALUES ('person-a')"))
    yield engine
    engine.dispose()


@pytest.fixture
async def reading(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


def _upgrade(url: str, workspaces: Collection[str] | None) -> None:
    command.upgrade(alembic_config(url, workspaces=workspaces), _REVISION)


def _downgrade(url: str, workspaces: Collection[str] | None = None) -> None:
    command.downgrade(alembic_config(url, workspaces=workspaces), _BEFORE)


def _run(engine: sa.Engine, sql: str, **values: Any) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(sql), values)


def _state(engine: sa.Engine, *, history: bool = True) -> dict[str, list[Any]]:
    """Every row of what the migration touches, with the history of each."""
    with engine.connect() as conn:
        found: dict[str, list[Any]] = {
            table: sorted(json.dumps(row, sort_keys=True) for row in conn.scalars(
                sa.text(f"SELECT to_jsonb(t) FROM {table} t")))  # noqa: S608 — fixed names
            for table in (*_TABLES, "managed_operation")}
        if history:
            found["history"] = [json.dumps(row, sort_keys=True) for row in conn.scalars(sa.text(
                "SELECT to_jsonb(h) FROM row_history h WHERE table_name = ANY(:tables) ORDER BY id"
            ), {"tables": [*_TABLES, "managed_operation"]})]
        return found


def _places(engine: sa.Engine) -> list[tuple[str, str, str]]:
    with engine.connect() as conn:
        return sorted(tuple(row) for row in conn.execute(sa.text(
            "SELECT action, resource_kind, resource_key FROM access_statement")))


def _give(engine: sa.Engine, place: str, *, kind: str = "workspace", action: str = "speak",
          effect: str = "deny", op: str = "given") -> None:
    _run(engine, "INSERT INTO access_statement VALUES "
         "('person-a', :action, :kind, :place, :effect, 'authored', :op, now())",
         kind=kind, place=place, action=action, effect=effect, op=op)


def _take_back(engine: sa.Engine, action: str, op: str) -> None:
    """As `SqlStatementRecord.change` does."""
    with engine.begin() as conn:
        for sql in ("UPDATE access_statement SET operation_id = :op WHERE action = :action",
                    "DELETE FROM access_statement WHERE action = :action AND :op <> ''"):
            conn.execute(sa.text(sql), {"action": action, "op": op})


def _change(engine: sa.Engine, place: str, *, state: str, op: str = "change",
            kind: str = "workspace") -> None:
    _run(engine, "INSERT INTO managed_operation (operation_id, kind, state, snapshot) VALUES "
         "(:op, 'sync_membership', :state, CAST(:snapshot AS jsonb))", op=op, state=state,
         snapshot=json.dumps({"kind": "sync_membership", "target_scope": {
             "kind": kind, "id": place}}))


def _everything(engine: sa.Engine, place: str, *, state: str = "complete") -> None:
    _give(engine, place)
    _change(engine, place, state=state)
    for sql in (
        "INSERT INTO managed_scoped_name (person_id, scope_kind, scope_id, nickname, operation_id) "
        "VALUES ('person-a', 'workspace', :place, 'Nick', 'change')",
        "INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source) "
        "VALUES ('person-a', 'workspace', :place, 'member', 'list')",
        "INSERT INTO managed_membership_support (person_id, scope_kind, scope_id, source) "
        "VALUES ('person-a', 'workspace', :place, 'list')",
        "INSERT INTO managed_observation (service, collection, scope_kind, scope_id, observed_ms, "
        "operation_id, effect) VALUES ('s', 'c', 'workspace', :place, 1, 'change', 'e')",
    ):
        _run(engine, sql, place=place)


def _moved(state: dict[str, list[Any]], place: str) -> dict[str, list[Any]]:
    """The same state with the workspace's name replaced by the instance's, wherever it stands."""
    text = json.dumps(state).replace("workspace", "instance").replace(
        f'\\"{place}\\"', '\\"instance\\"')
    return {table: rows if table == "history" else sorted(rows)
            for table, rows in json.loads(text).items()}


async def _told(engine: AsyncEngine, kind: str, key: str) -> list[tuple[Any, ...]]:
    changes = await changes_of(
        engine, SubjectsWhere((Place(kind, key, _ACTIONS),)), before=None, skip=0, limit=50)
    return [(c.action, c.effect, c.given, c.at, c.operation_id) for c in changes]


def test_all_that_stood_on_the_only_workspace_moves_and_comes_back(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _everything(before, "home")
    old = _state(before)
    _upgrade(clean_pg_url, {"home"})
    assert _state(before) == _moved(old, "home")
    _downgrade(clean_pg_url, {"home"})
    assert _state(before) == old
    _upgrade(clean_pg_url, {"home"})
    assert _state(before) == _moved(old, "home")


async def test_what_was_given_and_taken_back_there_is_told_of_the_instance(
    before: sa.Engine, clean_pg_url: str, reading: AsyncEngine,
) -> None:
    _give(before, "home", action="view", effect="allow", op="first")
    _take_back(before, "view", "second")
    _give(before, "home", op="third")
    was = await _told(reading, "workspace", "home")
    assert [(action, given, op) for action, _, given, _, op in was] == [
        ("speak", True, "third"), ("view", False, "second"), ("view", True, "first")]
    _upgrade(clean_pg_url, {"home"})
    assert await _told(reading, "instance", "instance") == was
    # What is taken back later ends the row that was given before the move.
    _take_back(before, "speak", "fourth")
    assert [(given, op) for _, _, given, _, op in await _told(reading, "instance", "instance")][
        :2] == [(False, "fourth"), (True, "third")]
    was = await _told(reading, "instance", "instance")
    _downgrade(clean_pg_url, {"home", "work"})
    assert await _told(reading, "workspace", "home") == was
    assert await _told(reading, "workspace", "work") == was


async def _restored(engine: AsyncEngine, at: datetime) -> list[tuple[str, str]]:
    """What a restore as of `at` writes, under the checks that hold now."""
    async with engine.connect() as conn:
        rows = [row async for part in as_of(conn, "access_statement", at) for row in part]
        await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
        await conn.execute(sa.text("DELETE FROM access_statement"))
        await conn.execute(
            sa.text(_insert_sql("access_statement", await _target_columns(
                conn, "access_statement"))), {"rows": json.dumps(rows)})
        held = [tuple(row) for row in await conn.execute(sa.text(
            "SELECT resource_kind, resource_key FROM access_statement ORDER BY 1, 2"))]
        await conn.rollback()
        return held


@pytest.mark.parametrize(("declared", "kept"), [
    ({"home"}, [("instance", "instance"), ("unit", "unit-a")]),
    ({"other", "work"}, [("unit", "unit-a")]),
])
async def test_a_restore_to_a_time_before_reads_what_is_held_now(
    before: sa.Engine, clean_pg_url: str, reading: AsyncEngine, declared: set[str],
    kept: list[tuple[str, str]],
) -> None:
    _give(before, "home")
    _give(before, "unit-a", kind="unit")
    with before.connect() as conn:
        at = conn.scalar(sa.text("SELECT clock_timestamp()"))
    _take_back(before, "speak", "later")
    _upgrade(clean_pg_url, declared)
    assert await _restored(reading, at) == kept


@pytest.mark.parametrize("declared", [{"home", "work"}, {"home", ""}, {""}])
@pytest.mark.parametrize("what", ["statement", "everything"])
def test_what_would_widen_or_cannot_be_told_stops_and_changes_nothing(
    before: sa.Engine, clean_pg_url: str, declared: set[str], what: str,
) -> None:
    if what == "statement":
        _give(before, "home")
    else:
        _everything(before, "home", state="incomplete")
    old = _state(before)
    said = "no longer says which workspace" if "" in declared else "would widen it to every unit"
    with pytest.raises(RuntimeError, match=said) as stopped:
        run_migrations(clean_pg_url, workspaces=declared)
    tables = ["access_statement"] if what == "statement" else [
        "access_statement", "managed_scoped_name", "managed_membership", "managed_operation"]
    counted = ", ".join(f"1 in {table} on 'home'" for table in tables)
    assert f"({counted})" in str(stopped.value)
    assert "person-a" not in str(stopped.value)
    assert _state(before) == old
    assert current_revision(clean_pg_url) == _BEFORE


def test_what_stands_on_a_workspace_no_longer_named_goes(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _everything(before, "gone", state="incomplete")
    _give(before, "home")
    _upgrade(clean_pg_url, {"home"})
    assert _places(before) == [("speak", "instance", "instance")]
    after = _state(before, history=False)
    assert not any(after[table] for table in _TABLES[1:])
    change, = map(json.loads, after["managed_operation"])
    assert (change["state"], change["outcome"], change["detail"]) == (
        "complete", "denied", "unknown-scope")


async def _bridge_starts(url: str) -> None:
    """As `deploy/signal-bridge` and the others do: it has the database and no policy.toml."""
    engine = start_database(url, **database_use_from_env({}))
    await engine.dispose()


async def _nora_starts(url: str, *, migrates: bool = True, workspaces: set[str]) -> None:
    engine = start_database(
        url, migrate_at_start=migrates, keep_connections=False, workspaces=workspaces)
    await engine.dispose()


async def test_a_bridge_that_migrates_first_starts_and_nora_finishes_the_move(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _everything(before, "home", state="incomplete")
    old = _state(before)
    await _bridge_starts(clean_pg_url)
    assert current_revision(clean_pg_url) == _REVISION
    assert _state(before) == old and waits_for_policy(clean_pg_url)
    await _bridge_starts(clean_pg_url)  # and once more, still before her
    # Nobody writes a new row on a workspace meanwhile, which would slip past the move.
    with pytest.raises(sa.exc.IntegrityError):
        _give(before, "home", action="view")
    with pytest.raises(DatabaseRefusedError, match="nora migrate"):
        await _nora_starts(clean_pg_url, migrates=False, workspaces={"home"})

    await _nora_starts(clean_pg_url, workspaces={"home"})
    assert _state(before) == _moved(old, "home") and not waits_for_policy(clean_pg_url)
    with before.connect() as conn:
        assert conn.scalar(sa.text(
            "SELECT count(*) FROM pg_constraint WHERE NOT convalidated AND conname = ANY(:ours)"),
            {"ours": [name for names in CHECKS.values() for name in names]}) == 0
    await _nora_starts(clean_pg_url, migrates=False, workspaces={"home"})
    await _bridge_starts(clean_pg_url)


async def test_nora_migrate_says_when_it_could_not_read_which_there_were(
    before: sa.Engine, clean_pg_url: str, env: Path,
) -> None:
    _give(before, "home")
    policy = load(env, require_secrets=False).policy_file
    kept = policy.read_text()
    policy.write_text("not = [toml")
    status, said = await _nora(env, "migrate")
    assert status != 0 and "policy.toml could not be read" in said, said
    policy.write_text(kept)
    status, said = await _nora(env, "migrate")
    assert status == 0 and not waits_for_policy(clean_pg_url), said


async def test_several_workspaces_stop_nora_after_a_bridge_and_the_bridge_goes_on(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _give(before, "home")
    old = _state(before)
    await _bridge_starts(clean_pg_url)
    with pytest.raises(RuntimeError, match="1 in access_statement on 'home'"):
        await _nora_starts(clean_pg_url, workspaces={"home", "work"})
    assert _state(before) == old and waits_for_policy(clean_pg_url)
    await _bridge_starts(clean_pg_url)
    _downgrade(clean_pg_url)  # the way back is open while nothing has moved
    assert _state(before) == old


def test_with_nothing_on_a_workspace_any_process_finishes(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _upgrade(clean_pg_url, None)
    assert not waits_for_policy(clean_pg_url)


def test_who_has_left_one_of_several_workspaces_stops_nothing(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _run(before, "INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source) "
         "VALUES ('person-a', 'workspace', 'home', 'left', 'list'), "
         "('person-a', 'unit', 'home', 'member', 'list')")
    _upgrade(clean_pg_url, None)
    assert waits_for_policy(clean_pg_url)
    run_migrations(clean_pg_url, workspaces={"home", "work"})
    member, = map(json.loads, _state(before)["managed_membership"])
    assert (member["scope_kind"], member["scope_id"]) == ("unit", "home")


def test_what_stands_on_the_instance_goes_back_to_each_of_several_workspaces(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _upgrade(clean_pg_url, {"home", "work"})
    _give(before, "instance", kind="instance")
    with pytest.raises(RuntimeError, match="nobody said which workspaces"):
        _downgrade(clean_pg_url)
    _downgrade(clean_pg_url, {"home", "work"})
    assert _places(before) == [("speak", "workspace", "home"), ("speak", "workspace", "work")]
    with before.connect() as conn:  # each has a history of its own, open at its one row
        assert conn.scalar(sa.text(
            "SELECT count(*) FROM row_history WHERE table_name = 'access_statement' "
            "AND superseded_at IS NULL AND image->>'resource_kind' = 'workspace'")) == 2


@pytest.mark.parametrize("declared", [{"home"}, {"home", "work"}])
def test_the_way_back_waits_for_what_the_release_before_cannot_read(
    before: sa.Engine, clean_pg_url: str, declared: set[str],
) -> None:
    _upgrade(clean_pg_url, declared)
    _give(before, "instance", kind="instance", action="manage_settings", effect="allow")
    with pytest.raises(RuntimeError, match="take them back first"):
        _downgrade(clean_pg_url, declared)
    _run(before, "DELETE FROM access_statement")
    _change(before, "instance", kind="instance", state="incomplete")
    old = _state(before)
    with pytest.raises(RuntimeError, match="unfinished"):
        _downgrade(clean_pg_url, declared)
    assert _state(before) == old
