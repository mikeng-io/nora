"""Read and end a commitment created before the content migration."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.migrations_runner import sync_url_for


@pytest.mark.fresh_database
def test_an_intention_without_content_can_be_ended_and_indexed(clean_pg_url):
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
        with conn.begin():
            row = conn.execute(sa.text("SELECT content, state FROM intention")).one()
            assert row == (None, "open")
            search = sa.text("SELECT text FROM graph_search WHERE graph_id = 'older-intention'")
            assert "Return the generated lantern." not in conn.execute(search).scalar_one()
            conn.execute(sa.text("""
                UPDATE intention SET state = 'ended', ending = 'leaked', ended_at = now(),
                    content = 'Return the generated lantern.'
                WHERE id = 'older-intention'
            """))
            assert "Return the generated lantern." in conn.execute(search).scalar_one()
