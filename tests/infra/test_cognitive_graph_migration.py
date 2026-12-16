"""The registry-era data and the two supported ways to reach graph storage."""

import subprocess

import psycopg
import pytest
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    prepare_graph_query_schema,
    run_migrations,
)
from scripts.restamp_graph_eval import restamp

_REGISTRY = "0164_resource_registry"
_CUTOVER = "0165_cognitive_graph_cutover"
_OLD_HEAD = "0228_presence_link_index"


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
    run_migrations(empty_pg_url)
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
            SELECT image->>'outcome' FROM row_history
            WHERE table_name = 'source_health' AND op = 'backfill'
        """).fetchall() == [("ok",)]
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

    with pytest.raises(RuntimeError, match="irreversible"):
        command.downgrade(cfg, _REGISTRY)


@pytest.mark.parametrize("prepare", [False, True])
def test_eval_restamp_requires_both_old_head_and_exact_schema(
    empty_pg_url, pg_admin, monkeypatch, prepare,
):
    database = make_url(empty_pg_url).database
    if prepare:
        prepare_graph_query_schema(empty_pg_url, reader_indexes=True)
    else:
        command.upgrade(alembic_config(empty_pg_url), _CUTOVER)
    monkeypatch.setenv("PGHOST", pg_admin.host)
    monkeypatch.setenv("PGPORT", str(pg_admin.port))
    monkeypatch.setenv("PGUSER", pg_admin.user)
    monkeypatch.setenv("PGPASSWORD", pg_admin.password)
    run = subprocess.run

    def dump_in_container(argv, **kwargs):
        # Use the server's pg_dump even on a runner without a matching client.
        return run(
            ["docker", "exec", "-e", f"PGPASSWORD={pg_admin.password}", pg_admin.container_id,
             argv[0], "-U", pg_admin.user, *argv[1:]], **kwargs,
        )

    monkeypatch.setattr(subprocess, "run", dump_in_container)
    with pytest.raises(ValueError, match="exactly one"):
        restamp(database)
    with psycopg.connect(dbname=database) as conn:
        conn.execute("UPDATE alembic_version SET version_num = %s", (_OLD_HEAD,))
        conn.execute("ALTER TABLE messages ADD COLUMN drift text")
    with pytest.raises(ValueError, match="schema differs"):
        restamp(database)
    assert current_revision(empty_pg_url) == _OLD_HEAD
    with psycopg.connect(dbname=database) as conn:
        conn.execute("ALTER TABLE messages DROP COLUMN drift")
    restamp(database)
    assert current_revision(empty_pg_url) == _CUTOVER


def test_eval_restamp_refuses_production_targets_before_connecting(monkeypatch):
    with pytest.raises(ValueError, match="refusing production"):
        restamp("nora")
    monkeypatch.setenv("PGPORT", "5435")
    with pytest.raises(ValueError, match="refusing production"):
        restamp("nora_eval")
