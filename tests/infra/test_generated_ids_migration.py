"""The migration to generated ids there and back: what stands on the tables it makes anew stops it,
and a person, an operation and a statement keep one id, in their row and in what a copy reads."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from nora.infra.sql import create_sql_engine, migrations_runner
from nora.infra.sql.engine import DatabaseRefusedError, create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, current_revision, run_migrations
from nora.infra.sql.snapshot_at import seed
from tests.conftest import _pg_database
from tests.infra.old_tables import up_to_the_drop

_BEFORE = next(
    str(step.down_revision)
    for step in ScriptDirectory.from_config(alembic_config("postgresql://")).walk_revisions()
    if step.revision.endswith("_generated_ids"))
_IDS = {table: sa.text(f"SELECT id FROM {table}")  # noqa: S608 - names of this file
        for table in ("managed_person", "managed_operation", "access_statement")}
_IMAGES = {
    table: sa.text("SELECT image->>'id' FROM row_history WHERE superseded_at IS NULL "  # noqa: S608
                   f"AND table_name = '{table}'") for table in _IDS}
_OF_THE_REGISTRY = sa.text("SELECT count(*) FROM row_history WHERE table_name = 'resource'")
_STALE = sa.text(
    "INSERT INTO row_history (table_name, row_key, op, image, recorded_at) VALUES "
    "('resource', '{\"key\": \"gone\"}', 'delete', '{\"key\": \"gone\"}', now())")


@pytest.fixture
def engine(before_the_drop_url: str) -> Iterator[sa.Engine]:
    """A database one step before, with a person whose row was changed once."""
    command.downgrade(alembic_config(before_the_drop_url), _BEFORE)
    engine = create_sync_engine(before_the_drop_url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO managed_person (person_id) VALUES ('ada')"))
        conn.execute(sa.text("UPDATE managed_person SET display_name = 'Ada'"))
        conn.execute(sa.text("INSERT INTO managed_operation (operation_id, kind, state) "
                             "VALUES ('given', 'delegate', 'complete')"))
        conn.execute(sa.text("INSERT INTO access_statement VALUES ('ada', 'speak', 'unit', "
                             "'friends', 'allow', 'authored', 'given', now())"))
    yield engine
    engine.dispose()


def test_rows_in_the_registry_stop_it_and_stay(engine: sa.Engine, before_the_drop_url: str) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO resource (kind, key, operation_id) "
                             "VALUES ('unit', 'friends', 'given')"))
        conn.execute(sa.text("INSERT INTO unit (key) VALUES ('friends')"))
    with pytest.raises(RuntimeError, match=r"^resource, unit: it holds rows"):
        run_migrations(before_the_drop_url)
    assert current_revision(before_the_drop_url) == _BEFORE
    with engine.connect() as conn:
        assert conn.scalars(sa.text("SELECT key FROM unit")).all() == ["friends"]


def test_who_and_what_stood_gets_an_id_forward_back_and_forward(
    engine: sa.Engine, before_the_drop_url: str,
) -> None:
    for _ in range(2):
        up_to_the_drop(before_the_drop_url)
        with engine.connect() as conn:
            ids = {table: conn.scalars(read).all() for table, read in _IDS.items()}
            assert all(len(held) == 1 and isinstance(held[0], UUID) for held in ids.values())
            # A copy of a later hour is made of these, and must bring each back under the same id.
            assert {table: conn.scalars(read).all() for table, read in _IMAGES.items()} == {
                table: [str(held[0])] for table, held in ids.items()}
        command.downgrade(alembic_config(before_the_drop_url), _BEFORE)
        with engine.connect() as conn:
            assert conn.scalars(sa.text("SELECT person_id FROM managed_person")).all() == ["ada"]
            assert [conn.scalars(read).all() for read in _IMAGES.values()] == [[None]] * 3


async def test_a_copy_keeps_what_points_at_a_row_from_before(
    engine: sa.Engine, before_the_drop_url: str, pg_admin, pg_template,
) -> None:
    with engine.begin() as conn:
        conn.execute(_STALE)  # of an import that was taken back: its keys are words
    run_migrations(before_the_drop_url)
    with engine.begin() as conn:
        assert conn.scalar(_OF_THE_REGISTRY) == 0
        conn.execute(sa.text(
            "INSERT INTO resource (kind, state, waiting_since, waiting_for_id, operation_id) "
            "SELECT 'room', 'waiting', now(), p.id, o.id FROM managed_person p, "
            "managed_operation o"))
    with _pg_database(pg_admin, pg_template) as target_url:
        source, target = create_sql_engine(before_the_drop_url), create_sql_engine(target_url)
        try:
            report = await seed(source, target, datetime.now(UTC))
        finally:
            await source.dispose()
            await target.dispose()
    assert (report.copied["resource"], report.orphaned) == (1, {})


def test_going_back_leaves_no_history_of_rows_named_by_id(
    engine: sa.Engine, before_the_drop_url: str,
) -> None:
    up_to_the_drop(before_the_drop_url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO resource (kind, slug, operation_id) "
                             "SELECT 'unit', 'friends', id FROM managed_operation"))
        conn.execute(sa.text("DELETE FROM resource"))
        assert conn.scalar(_OF_THE_REGISTRY) == 2
    command.downgrade(alembic_config(before_the_drop_url), _BEFORE)
    with engine.connect() as conn:
        assert conn.scalar(_OF_THE_REGISTRY) == 0


def test_an_older_server_is_told_apart_before_anything_changes(
    engine: sa.Engine, before_the_drop_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(migrations_runner, "_server_version", lambda _url: 170_006)
    with pytest.raises(DatabaseRefusedError, match=(
            r"needs PostgreSQL 18 or newer and the server is 17\. Nothing was changed, so the "
            r"version of Nora before this one still runs")):
        run_migrations(before_the_drop_url)
    assert current_revision(before_the_drop_url) == _BEFORE
