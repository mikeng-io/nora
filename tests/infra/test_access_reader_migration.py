"""The migration gives the bridges' access list the statements, on an installation whose
provisioning is not run again, and leaves one without the role as it is."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config

pytestmark = pytest.mark.own_postgres  # the role is the whole server's, under its real name

_MAY = sa.text("SELECT has_table_privilege('nora_access_reader', 'access_statement', :right)")


@pytest.mark.parametrize("has_the_role", [True, False])
def test_it_gives_the_role_that_is_there_a_look_and_no_more(
    pg_url: str, has_the_role: bool,
) -> None:
    step = next(step for step in ScriptDirectory.from_config(
        alembic_config(pg_url)).walk_revisions()
        if step.revision.endswith("_access_reader_statements"))
    engine = create_sync_engine(pg_url)
    try:
        # A role is the whole server's, so it is made and forgotten in one transaction.
        with engine.connect() as conn, conn.begin() as change:
            if has_the_role:
                conn.execute(sa.text("CREATE ROLE nora_access_reader NOLOGIN"))
                assert not conn.scalar(_MAY, {"right": "SELECT"})
            with Operations.context(MigrationContext.configure(conn)):
                step.module.upgrade()
            if has_the_role:
                assert [conn.scalar(_MAY, {"right": right}) for right in (
                    "SELECT", "INSERT", "UPDATE", "DELETE")] == [True, False, False, False]
            change.rollback()
    finally:
        engine.dispose()
