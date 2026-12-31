"""The table of blocks goes with its history and with whatever it held, and comes back empty and
under history again for a release that still reads it."""

from __future__ import annotations

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config

_THERE = sa.text("SELECT to_regclass('public.managed_authority_block') IS NOT NULL")
_KEPT = sa.text(
    "SELECT count(*) FROM row_history WHERE table_name = 'managed_authority_block'")


def test_the_blocks_go_with_their_history_and_come_back_empty(clean_pg_url: str) -> None:
    step = next(step for step in ScriptDirectory.from_config(
        alembic_config(clean_pg_url)).walk_revisions()
        if step.revision.endswith("_no_authority_block"))
    engine = create_sync_engine(clean_pg_url)
    try:
        with engine.connect() as conn, conn.begin() as change:
            assert not conn.scalar(_THERE)
            with Operations.context(MigrationContext.configure(conn)):
                step.module.downgrade()
                conn.execute(sa.text(
                    "INSERT INTO managed_authority_block (subject_id, operation_id) VALUES "
                    "(NULL, 'generated-operation'), ('generated-person', 'generated-operation')"))
                conn.execute(sa.text("DELETE FROM managed_authority_block"))
                assert conn.scalar(_KEPT)
                step.module.upgrade()
            assert (conn.scalar(_THERE), conn.scalar(_KEPT)) == (False, 0)
            change.rollback()
    finally:
        engine.dispose()
