"""Read and end a commitment created before the content migration."""

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.migrations_runner import alembic_config, sync_url_for


@pytest.mark.fresh_database
def test_intention_content_migration_round_trips_an_older_row(clean_pg_url):
    cfg = alembic_config(clean_pg_url)
    prior = "0221_media_reading_summary"
    command.downgrade(cfg, prior)
    with sa.create_engine(sync_url_for(clean_pg_url)).connect() as conn:
        with conn.begin():
            conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind, table_name)
                VALUES ('older-intention', 'generated-unit', 'intention', 'intention')
            """))
            conn.execute(sa.text("""
                INSERT INTO intention
                    (id, unit, kind, basis, state, exposure, writer, owner, owed_to, form,
                     done_when_form, done_when, delivery_mode, deadline)
                VALUES ('older-intention', 'generated-unit', 'intention', 'committed', 'open',
                        'internal', 'fixture', 'nora', 'nora', 'achieve', 'untyped',
                        '"A generated condition"'::jsonb, 'when_it_comes_up', now())
            """))
        command.upgrade(cfg, "head")
        with conn.begin():
            row = conn.execute(sa.text("SELECT content, state FROM intention")).one()
            assert row == (None, "open")
            search = sa.text("SELECT text FROM graph_search WHERE graph_id = 'older-intention'")
            legacy_index = conn.execute(search).scalar_one()
            conn.execute(sa.text("""
                UPDATE intention SET state = 'ended', ending = 'leaked', ended_at = now(),
                    content = 'Return the generated lantern.'
                WHERE id = 'older-intention'
            """))
            assert "Return the generated lantern." in conn.execute(search).scalar_one()
        command.downgrade(cfg, prior)
        with conn.begin():
            columns = sa.inspect(conn).get_columns("intention")
            assert "content" not in {column["name"] for column in columns}
            assert conn.execute(sa.text("SELECT state, ending FROM intention")).one() == (
                "ended", "leaked",
            )
            assert conn.execute(search).scalar_one() == legacy_index
    command.upgrade(cfg, "head")
