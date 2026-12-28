"""Alembic's environment for Postgres, run synchronously at start-up.

`schema.METADATA` is read when it is configured, never imported by name: a test
that swaps it to simulate drift would otherwise compare against the old one.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection

from nora.infra.sql import schema  # module, not the METADATA object
from nora.infra.sql.engine import create_sync_engine

config = context.config


# Reflection gives these back as plain columns, so autogenerate would replace them
# for ever. `EXPECTED_DESC_INDEXES` has a row for each; without it nothing checks it.
_DESC_EXPRESSION_INDEXES = frozenset({
    "idx_messages_conv_ts", "idx_presence_member_ts", "idx_tool_call_log_conv_ts",
    "idx_presence_stays_subject_ts", "idx_presence_trips_subject_started",
    "idx_q_history_graph_at",
    # The words of a search row and of what a claim is called (0244), as above.
    "idx_graph_search_words", "idx_claim_called_words",
})


def include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    return not (type_ == "index" and name in _DESC_EXPRESSION_INDEXES)


def _url() -> str:
    """CLI override: `alembic -x db=postgresql+psycopg://…`.

    Wired deliberately. The override is a full SQLAlchemy URL (a scratch
    database), so a command meant for a copy never silently runs against the
    URL the Config carries.
    """
    override = context.get_x_argument(as_dictionary=True).get("db")
    if override:
        return override
    url = config.get_main_option("sqlalchemy.url")
    if url is None:
        raise RuntimeError("alembic Config has no sqlalchemy.url")
    return url


def _configure(**kw: Any) -> None:
    context.configure(
        target_metadata=schema.METADATA,
        include_object=include_object,
        compare_type=True,
        compare_server_default=True,
        **kw,
    )


def run_migrations_offline() -> None:
    _configure(url=_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


@contextmanager
def _index_maintenance(connection: Connection) -> Iterator[None]:
    if not config.attributes.get("serial_index_maintenance"):
        yield
        return

    previous = connection.exec_driver_sql("SHOW max_parallel_maintenance_workers").scalar_one()
    # The preparation session's setting survives Alembic's autocommit blocks.
    connection.exec_driver_sql("SET max_parallel_maintenance_workers = 0")
    connection.commit()
    try:
        yield
    finally:
        if not connection.invalidated:
            connection.rollback()
            connection.execute(text("""
                SELECT set_config('max_parallel_maintenance_workers', :previous, false)
            """), {"previous": previous})
            connection.commit()


def run_migrations_online() -> None:
    connectable = create_sync_engine(_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection, _index_maintenance(connection):
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
