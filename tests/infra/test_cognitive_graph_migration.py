"""The registry-era data and the two supported ways to reach graph storage."""

import psycopg
import pytest
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import (
    alembic_config,
    prepare_graph_query_schema,
)
from tests.infra.old_tables import up_to_the_drop

_REGISTRY = "0164_resource_registry"


@pytest.mark.parametrize("prepare", [False, True])
def test_registry_upgrade_keeps_history_and_revokes_hidden_inputs(empty_pg_url, pg_admin, prepare):
    cfg = alembic_config(empty_pg_url)
    command.upgrade(cfg, _REGISTRY)
    dsn = pg_admin.dsn(make_url(empty_pg_url).database)
    with psycopg.connect(dsn) as conn:
        conn.execute("""
            INSERT INTO entity (id, kind, unit, name) VALUES ('former', 'person', 'u', 'Example');
            INSERT INTO presence_places (circle_id, place_id, name, lat, lng, updated_ms)
            VALUES ('circle', 'place', 'Park', 1, 2, 1000);
            INSERT INTO source_health (source, event, outcome, at_ms)
            VALUES ('presence', 'poll', 'ok', 1000);
            INSERT INTO rollup_build (code_version, params_sha256, status, created_at)
            VALUES ('fixture', 'fixture', 'current', to_timestamp(1));
            INSERT INTO rollup_outing
                (build_id, unit, lineage, valid_from_ms, valid_to_ms, as_of_ms, persons, lat, lng)
            SELECT id, 'u', '[["presence","example",null]]', 1, 2, 2, ARRAY['example'], 1, 2
            FROM rollup_build;
            INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, ts,
                                  hidden_at)
            VALUES ('signal', 'room', 'group', 'example', 1000, 2000)
        """)

    if prepare:
        prepare_graph_query_schema(empty_pg_url, reader_indexes=True)
    up_to_the_drop(empty_pg_url)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT id FROM legacy_entity").fetchall() == [("former",)]
        assert conn.execute("""
            SELECT image->>'id' FROM row_history WHERE table_name = 'legacy_entity'
        """).fetchall() == [("former",)]
        assert conn.execute("""
            SELECT row_key, image->>'exposure' FROM row_history
            WHERE table_name = 'presence_places' ORDER BY id
        """).fetchall() == [
            ({"circle_id": "circle", "place_id": "place", "unit": None}, exposure)
            for exposure in (None, "location")
        ]
        assert conn.execute("""
            SELECT outcome, units, (SELECT count(*) FROM row_history
                                    WHERE table_name = 'source_health')
            FROM source_health
        """).fetchall() == [("ok", None, 0)]
        assert conn.execute("""
            SELECT unit, graph_id, exposure, build_lineage FROM rollup_outing
        """).fetchall() == [("u", None, "internal", [["presence", "example", None]])]
        assert conn.execute("""
            SELECT image->'build_lineage', image ? 'lineage' FROM row_history
            WHERE table_name = 'rollup_outing'
        """).fetchall() == [([["presence", "example", None]], False)]
        assert conn.execute("""
            SELECT revoked_at = to_timestamp(2) FROM graph_aggregate_revocation
            WHERE family = 'rollup_build'
        """).fetchall() == [(True,)]
        # A held reading stops a downgrade earlier, at the revision that merged the copies.
        conn.execute("DELETE FROM source_health")

    with pytest.raises(RuntimeError, match="irreversible"):
        command.downgrade(cfg, _REGISTRY)
