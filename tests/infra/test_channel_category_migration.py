"""0212_channel_category up, down and up on a stored channel."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import alembic_config, run_migrations

_BEFORE, _REVISION = "0211_presence_person_indexes", "0212_channel_category"


def test_a_stored_channel_stays_and_its_category_starts_unknown(clean_pg_url: str) -> None:
    run_migrations(clean_pg_url)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    stored = sa.text("SELECT * FROM resource_channel_observation")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO resource_channel_observation VALUES "
                                 "('guild', 'channel', 'hall', false, true, 'Games')"))
        command.downgrade(alembic_config(clean_pg_url), _BEFORE)
        with engine.connect() as conn:
            assert conn.execute(stored).all() == [("guild", "channel", "hall", False, True)]
        command.upgrade(alembic_config(clean_pg_url), _REVISION)
        with engine.connect() as conn:
            assert conn.execute(stored).all() == [("guild", "channel", "hall", False, True, None)]
    finally:
        engine.dispose()
