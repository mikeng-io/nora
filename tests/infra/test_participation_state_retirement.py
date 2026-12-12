import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.migrations_runner import alembic_config, sync_url_for


@pytest.mark.fresh_database
def test_retiring_the_cursor_closes_its_history_and_rollback_restores_capture(empty_pg_url):
    cfg = alembic_config(empty_pg_url)
    previous = "0210_media_revocation_ready"
    retired = "0211_retire_participation"
    insert = sa.text(
        "INSERT INTO participation_window_state (platform, conversation_id, last_window_end_at) "
        "VALUES ('signal', 'generated-room', :cursor)"
    )
    history = sa.text(
        "SELECT op, (image->>'last_window_end_at')::bigint, superseded_at IS NULL "
        "FROM row_history WHERE table_name = 'participation_window_state' ORDER BY id"
    )

    command.upgrade(cfg, previous)
    engine = sa.create_engine(sync_url_for(empty_pg_url))
    try:
        with engine.begin() as conn:
            conn.execute(insert, {"cursor": 1000})
            assert conn.execute(history).all() == [("insert", 1000, True)]

        command.upgrade(cfg, retired)
        with engine.connect() as conn:
            assert not sa.inspect(conn).has_table("participation_window_state")
            assert conn.execute(history).all() == [("insert", 1000, False), ("delete", 1000, True)]

        command.downgrade(cfg, previous)
        with engine.begin() as conn:
            assert conn.execute(sa.text("SELECT * FROM participation_window_state")).all() == []
            conn.execute(insert, {"cursor": 2000})
            assert conn.execute(history).all() == [
                ("insert", 1000, False), ("delete", 1000, False), ("insert", 2000, True),
            ]
        with (
            pytest.raises(sa.exc.DBAPIError, match="would bypass row_history"),
            engine.begin() as conn,
        ):
            conn.execute(sa.text("TRUNCATE participation_window_state"))
    finally:
        engine.dispose()
