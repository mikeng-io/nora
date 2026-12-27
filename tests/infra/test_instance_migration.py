"""0225_instance: what stood on the one workspace stands on the instance, and nothing widens."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import alembic_config, run_migrations

_REVISION = "0225_instance"
_BEFORE = f"{_REVISION}-1"
_OP = "generated-op"
_TABLES = ("access_statement", "managed_scoped_name", "managed_membership",
           "managed_membership_support", "managed_observation")


@pytest.fixture
def before(clean_pg_url: str) -> Iterator[sa.Engine]:
    """A database of the release before, with one person."""
    run_migrations(clean_pg_url)
    command.downgrade(alembic_config(clean_pg_url), _BEFORE)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO managed_person (person_id) VALUES ('person-a')"))
    yield engine
    engine.dispose()


def _upgrade(url: str, workspaces: Collection[str] | None) -> None:
    command.upgrade(alembic_config(url, workspaces=workspaces), _REVISION)


def _state(engine: sa.Engine) -> dict[str, list[tuple[Any, ...]]]:
    with engine.connect() as conn:
        found = {
            table: sorted(tuple(map(str, row)) for row in conn.execute(
                sa.text(f"SELECT * FROM {table}")))  # noqa: S608 — fixed names
            for table in _TABLES}
        found["journal"] = [tuple(row) for row in conn.execute(sa.text(
            "SELECT operation_id, state, snapshot FROM managed_operation ORDER BY 1"))]
        return found


def _place(engine: sa.Engine, *, statement: str | None = None, everything: str | None = None,
           action: str = "speak", effect: str = "deny") -> None:
    with engine.begin() as conn:
        def write(sql: str, **values: Any) -> None:
            conn.execute(sa.text(sql), values)

        if statement is not None:
            write("INSERT INTO access_statement VALUES "
                  "('person-a', :action, 'workspace', :ws, :effect, 'authored', :op, now())",
                  ws=statement, action=action, effect=effect, op=_OP)
        if everything is None:
            return
        scope = {"ws": everything, "op": _OP}
        snapshot = json.dumps({"kind": "sync_membership", "target_scope": {
            "kind": "workspace", "id": everything}})
        write("INSERT INTO managed_operation (operation_id, kind, state, snapshot) VALUES "
              "(:op, 'sync_membership', 'incomplete', CAST(:snapshot AS jsonb))",
              op=_OP, snapshot=snapshot)
        write("INSERT INTO managed_scoped_name (person_id, scope_kind, scope_id, nickname, "
              "operation_id) VALUES ('person-a', 'workspace', :ws, 'Nick', :op)", **scope)
        write("INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source) "
              "VALUES ('person-a', 'workspace', :ws, 'member', 'list')", ws=everything)
        write("INSERT INTO managed_membership_support (person_id, scope_kind, scope_id, source) "
              "VALUES ('person-a', 'workspace', :ws, 'list')", ws=everything)
        write("INSERT INTO managed_observation (service, collection, scope_kind, scope_id, "
              "observed_ms, operation_id, effect) "
              "VALUES ('s', 'c', 'workspace', :ws, 1, :op, 'e')", **scope)


def test_all_that_stood_on_the_only_workspace_moves_and_comes_back(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _place(before, statement="home", everything="home")
    old = _state(before)
    _upgrade(clean_pg_url, {"home"})
    moved = _state(before)
    assert "workspace" not in str(moved) and "home" not in str(moved)
    assert str(moved).replace("'instance', 'instance'", "'workspace', 'home'").replace(
        "{'id': 'instance', 'kind': 'instance'}", "{'id': 'home', 'kind': 'workspace'}"
    ) == str(old)

    command.downgrade(alembic_config(clean_pg_url, workspaces={"home"}), _BEFORE)
    assert _state(before) == old


@pytest.mark.parametrize("declared", [{"home", "work"}, {"work"}, None])
@pytest.mark.parametrize("what", ["statement", "everything"])
def test_what_would_widen_or_cannot_be_told_stops_and_changes_nothing(
    before: sa.Engine, clean_pg_url: str, declared: set[str] | None, what: str,
) -> None:
    _place(before, **{what: "home"})  # type: ignore[arg-type]
    old = _state(before)
    said = "has not read policy.toml" if declared is None else "would widen it to every unit"
    with pytest.raises(RuntimeError, match=said) as stopped:
        _upgrade(clean_pg_url, declared)
    counted = ("1 in access_statement" if what == "statement"
               else "1 in managed_scoped_name, 1 in managed_membership, 1 in managed_operation"
               if declared else "1 in managed_scoped_name, 1 in managed_membership, "
               "1 in managed_membership_support, 1 in managed_observation, 1 in managed_operation")
    assert f"({counted})" in str(stopped.value)
    assert "person-a" not in str(stopped.value)
    assert _state(before) == old
    with before.connect() as conn:
        assert conn.scalar(sa.text("SELECT version_num FROM alembic_version")) != _REVISION


def test_with_nothing_on_a_workspace_any_process_migrates(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _upgrade(clean_pg_url, None)
    assert _state(before)["access_statement"] == []


def test_who_has_left_one_of_several_workspaces_stops_nothing(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    with before.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source) "
            "VALUES ('person-a', 'workspace', 'home', 'left', 'list'), "
            "('person-a', 'unit', 'home', 'member', 'list')"))
    with pytest.raises(RuntimeError, match="has not read"):
        _upgrade(clean_pg_url, None)  # whether that was the only one is not known here
    _upgrade(clean_pg_url, {"home", "work"})
    assert [row[1:4] for row in _state(before)["managed_membership"]] == [
        ("unit", "home", "member")]


def test_what_stands_on_the_instance_goes_back_to_each_of_several_workspaces(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _upgrade(clean_pg_url, {"home", "work"})
    with before.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO access_statement VALUES ('person-a', 'speak', 'instance', 'instance', "
            "'deny', 'authored', 'op', now())"))
    with pytest.raises(RuntimeError, match="nobody said which workspaces"):
        command.downgrade(alembic_config(clean_pg_url), _BEFORE)
    command.downgrade(alembic_config(clean_pg_url, workspaces={"home", "work"}), _BEFORE)
    assert [row[2:4] for row in _state(before)["access_statement"]] == [
        ("workspace", "home"), ("workspace", "work")]


def test_an_action_the_release_before_does_not_know_is_taken_back_first(
    before: sa.Engine, clean_pg_url: str,
) -> None:
    _upgrade(clean_pg_url, {"home"})
    with before.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO access_statement VALUES ('person-a', 'manage_settings', 'instance', "
            "'instance', 'allow', 'authored', 'op', now())"))
    with pytest.raises(RuntimeError, match="take them back first"):
        command.downgrade(alembic_config(clean_pg_url, workspaces={"home"}), _BEFORE)
