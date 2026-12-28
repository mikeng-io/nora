"""The migration to generated ids there and back: what stands on the tables it makes anew stops it,
and a person, an operation and a statement stay with an id beside what named them."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, current_revision, run_migrations

_BEFORE = next(
    str(step.down_revision)
    for step in ScriptDirectory.from_config(alembic_config("postgresql://")).walk_revisions()
    if step.revision.endswith("_generated_ids"))
_IDS = {table: sa.text(f"SELECT id FROM {table}")  # noqa: S608 - names of this file
        for table in ("managed_person", "managed_operation", "access_statement")}
_IMAGES = sa.text("SELECT DISTINCT image->>'id' FROM row_history "
                  "WHERE table_name = 'managed_person' AND row_key->>'person_id' = 'ada'")


@pytest.fixture
def engine(clean_pg_url: str) -> Iterator[sa.Engine]:
    """A database one step before, with a person whose row was changed once."""
    command.downgrade(alembic_config(clean_pg_url), _BEFORE)
    engine = create_sync_engine(clean_pg_url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO managed_person (person_id) VALUES ('ada')"))
        conn.execute(sa.text("UPDATE managed_person SET display_name = 'Ada'"))
        conn.execute(sa.text("INSERT INTO managed_operation (operation_id, kind, state) "
                             "VALUES ('given', 'delegate', 'complete')"))
        conn.execute(sa.text("INSERT INTO access_statement VALUES ('ada', 'speak', 'unit', "
                             "'friends', 'allow', 'authored', 'given', now())"))
    yield engine
    engine.dispose()


def test_rows_in_the_registry_stop_it_and_stay(engine: sa.Engine, clean_pg_url: str) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO resource (kind, key, operation_id) "
                             "VALUES ('unit', 'friends', 'given')"))
        conn.execute(sa.text("INSERT INTO unit (key) VALUES ('friends')"))
    with pytest.raises(RuntimeError, match=r"^resource, unit: it holds rows"):
        run_migrations(clean_pg_url)
    assert current_revision(clean_pg_url) == _BEFORE
    with engine.connect() as conn:
        assert conn.scalars(sa.text("SELECT key FROM unit")).all() == ["friends"]


def test_who_and_what_stood_gets_an_id_forward_back_and_forward(
    engine: sa.Engine, clean_pg_url: str,
) -> None:
    for _ in range(2):
        run_migrations(clean_pg_url)
        with engine.connect() as conn:
            ids = {table: conn.scalars(read).all() for table, read in _IDS.items()}
            assert all(len(held) == 1 and isinstance(held[0], UUID) for held in ids.values())
            # A restore to an earlier hour must bring the person back under the same id.
            assert conn.scalars(_IMAGES).all() == [str(ids["managed_person"][0])]
        command.downgrade(alembic_config(clean_pg_url), _BEFORE)
        with engine.connect() as conn:
            assert conn.scalars(sa.text("SELECT person_id FROM managed_person")).all() == ["ada"]
            assert conn.scalars(_IMAGES).all() == [None]
