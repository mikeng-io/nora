"""The instance migration: with nothing on a level that goes it runs for whoever migrates, and what
stands on one stops it before anything changed, on the way there and on the way back."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, current_revision
from tests.infra.old_tables import up_to_the_drop

_BEFORE = next(
    str(step.down_revision)
    for step in ScriptDirectory.from_config(alembic_config("postgresql://")).walk_revisions()
    if step.revision.endswith("_instance"))
_TABLES = ("access_statement", "managed_membership", "managed_membership_support",
           "managed_observation", "managed_operation", "managed_scoped_name", "row_history")
_STATEMENT = ("INSERT INTO access_statement VALUES ('ada', 'speak', :kind, :key, :effect, "
              "'authored', 'given', now())")
_MEMBER = ("INSERT INTO managed_membership (person_id, scope_kind, scope_id, state, source) "
           "VALUES ('ada', :kind, :key, :state, 'list')")
_NICKNAME = ("INSERT INTO managed_scoped_name (person_id, scope_kind, scope_id, nickname, "
             "operation_id) VALUES ('ada', :kind, :key, 'Nick', 'given')")
_CHANGE = ("INSERT INTO managed_operation (operation_id, kind, state, snapshot) VALUES "
           "('open', 'delegate', :state, jsonb_build_object('target_scope', "
           "jsonb_build_object('kind', CAST(:kind AS text), 'id', CAST(:key AS text))))")


@pytest.fixture
def engine(before_the_drop_url: str) -> Iterator[sa.Engine]:
    engine = create_sync_engine(before_the_drop_url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO managed_person (person_id) VALUES ('ada')"))
        conn.execute(sa.text("INSERT INTO managed_operation (operation_id, kind, state) "
                             "VALUES ('given', 'delegate', 'complete')"))
    yield engine
    engine.dispose()


def _write(engine: sa.Engine, sql: str, **values: str) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text(sql), values)


def _back(url: str) -> None:
    command.downgrade(alembic_config(url), _BEFORE)


def _held(engine: sa.Engine) -> dict[str, list[Any]]:
    with engine.connect() as conn:
        return {table: sorted(json.dumps(row, sort_keys=True) for row in conn.scalars(
            # A later migration gives rows an id, and another one each time it runs.
            sa.text(f"SELECT to_jsonb(t) - 'id' FROM {table} t"))) for table in _TABLES}  # noqa: S608


@pytest.mark.parametrize(("sql", "said", "values"), [
    (_STATEMENT, "1 statement(s) on workspace 'home'", {"effect": "allow"}),
    (_STATEMENT, "1 statement(s) on workspace 'home'", {"effect": "deny"}),
    (_MEMBER, "1 member(s) on workspace 'home'", {"state": "member"}),
    (_NICKNAME, "1 nickname(s) on workspace 'home'", {}),
    (_CHANGE, "1 unfinished change(s) on workspace 'home'", {"state": "incomplete"}),
])
def test_what_stands_on_a_workspace_stops_it_and_nothing_changed(
    engine: sa.Engine, before_the_drop_url: str, sql: str, said: str, values: dict[str, str],
) -> None:
    _back(before_the_drop_url)
    _write(engine, sql, kind="workspace", key="home", **values)
    before = _held(engine)
    with pytest.raises(RuntimeError) as stopped:
        up_to_the_drop(before_the_drop_url)
    assert str(stopped.value).startswith(f"{said}: ") and "ada" not in str(stopped.value)
    assert _held(engine) == before and current_revision(before_the_drop_url) == _BEFORE


def test_what_says_nothing_goes_and_the_rest_stays_forward_back_and_forward(
    engine: sa.Engine, before_the_drop_url: str,
) -> None:
    _write(engine, _STATEMENT, kind="unit", key="friends", effect="deny")
    _write(engine, _MEMBER, kind="unit", key="friends", state="member")
    kept = {name: rows for name, rows in _held(engine).items() if name != "row_history"}
    _back(before_the_drop_url)
    _write(engine, _MEMBER, kind="workspace", key="home", state="left")
    _write(engine, "INSERT INTO managed_membership_support (person_id, scope_kind, scope_id, "
           "source) VALUES ('ada', 'workspace', 'home', 'list')")
    up_to_the_drop(before_the_drop_url)
    assert {name: _held(engine)[name] for name in kept} == kept

    # Going back lets nobody in: what the instance allows goes with it.
    _write(engine, _STATEMENT, kind="instance", key="instance", effect="allow")
    _write(engine, _NICKNAME, kind="instance", key="instance")
    _write(engine, _MEMBER, kind="instance", key="instance", state="member")
    _back(before_the_drop_url)
    assert {name: _held(engine)[name] for name in kept} == kept
    up_to_the_drop(before_the_drop_url)
    assert {name: _held(engine)[name] for name in kept} == kept


def test_the_registrys_instance_takes_the_one_key_and_gives_it_back(
    engine: sa.Engine, before_the_drop_url: str,
) -> None:
    """An import by the release before called it as policy.toml called the workspace."""
    _back(before_the_drop_url)
    _write(engine, "INSERT INTO resource (kind, key, operation_id) VALUES "
           "('instance', 'home', 'given'), ('unit', 'home', 'given')")
    _write(engine, "INSERT INTO unit (key) VALUES ('home')")
    keys = sa.text("SELECT kind, key FROM resource ORDER BY 1")
    standing = sa.text("SELECT row_key->>'key' FROM row_history WHERE table_name = 'resource' AND "
                       "superseded_at IS NULL AND op <> 'delete' AND row_key->>'kind' = 'instance'")
    def on(url: str) -> None:  # no further: a later migration makes the table anew
        command.upgrade(alembic_config(url), "0231_instance")

    for move, key in ((on, "instance"), (_back, "default"), (on, "instance")):
        move(before_the_drop_url)
        with engine.connect() as conn:
            assert conn.execute(keys).tuples().all() == [("instance", key), ("unit", "home")]
            assert conn.scalars(standing).all() == [key]


@pytest.mark.parametrize(("sql", "said", "values"), [
    (_STATEMENT, "1 deny statement(s) on instance 'instance'", {"effect": "deny"}),
    (_CHANGE, "1 unfinished change(s) on instance 'instance'", {"state": "incomplete"}),
])
def test_a_deny_on_the_instance_stops_the_way_back_and_nothing_changed(
    engine: sa.Engine, before_the_drop_url: str, sql: str, said: str, values: dict[str, str],
) -> None:
    _write(engine, sql, kind="instance", key="instance", **values)
    before, stood = _held(engine), current_revision(before_the_drop_url)
    with pytest.raises(RuntimeError) as stopped:
        _back(before_the_drop_url)
    assert str(stopped.value).startswith(f"{said}: ")
    assert _held(engine) == before and current_revision(before_the_drop_url) == stood
