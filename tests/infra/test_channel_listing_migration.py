"""0194_channel_listing up, down and up on rows, and up on a database restored from a dump."""

from __future__ import annotations

import subprocess
from typing import Any

import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import alembic_config, run_migrations

_BEFORE, _REVISION = "0193_revoked_one_plan", "0194_channel_listing"


def _connect(url: str) -> sa.Engine:
    return sa.create_engine(make_url(url).set(drivername="postgresql+psycopg"))


def _names(conn: sa.Connection) -> list[str]:
    return list(conn.execute(sa.text(
        "SELECT name FROM resource_channel_observation ORDER BY name")).scalars())


def _listings(conn: sa.Connection) -> int | None:
    if conn.execute(sa.text("SELECT to_regclass('resource_channel_listing')")).scalar() is None:
        return None
    return conn.execute(sa.text("SELECT count(*) FROM resource_channel_listing")).scalar_one()


def _observe(conn: sa.Connection) -> None:
    conn.execute(sa.text("INSERT INTO resource_channel_observation VALUES "
                         "('guild', 'channel', 'hall', false, true)"))


def test_the_listing_table_goes_and_returns_empty_and_the_channels_stay(
    before_the_drop_url: str,
) -> None:
    engine = _connect(before_the_drop_url)
    try:
        with engine.begin() as conn:
            _observe(conn)
            conn.execute(sa.text("INSERT INTO resource_channel_listing VALUES ('guild', now())"))
        command.downgrade(alembic_config(before_the_drop_url), _BEFORE)
        with engine.connect() as conn:
            assert (_listings(conn), _names(conn)) == (None, ["hall"])
        command.upgrade(alembic_config(before_the_drop_url), _REVISION)
        with engine.connect() as conn:
            assert (_listings(conn), _names(conn)) == (0, ["hall"])
    finally:
        engine.dispose()


def test_a_database_restored_from_a_dump_takes_the_migration(
    pg_url: str, empty_pg_url: str, pg_admin: Any,
) -> None:
    target = _connect(pg_url)
    with target.begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    command.upgrade(alembic_config(empty_pg_url), _BEFORE)
    source = _connect(empty_pg_url)
    try:
        with source.begin() as conn:
            _observe(conn)
        _copy(pg_admin, str(source.url.database), str(target.url.database))
        run_migrations(pg_url)
        with target.connect() as conn:
            assert (_listings(conn), _names(conn)) == (0, ["hall"])
    finally:
        source.dispose()
        target.dispose()


def _copy(admin: Any, source: str, target: str) -> None:
    subprocess.run(  # noqa: S603 - fixed argv, trusted testcontainer id
        ["docker", "exec", "-e", f"PGPASSWORD={admin.password}", admin.container_id, "sh", "-c",
         'pg_dump -U "$0" -d "$1" -Fc | pg_restore -U "$0" -d "$2" --exit-on-error',
         admin.user, source, target], capture_output=True, text=True, check=True)
