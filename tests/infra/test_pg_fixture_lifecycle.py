"""Real PostgreSQL clone ownership and isolation, including committed state."""

import time

import psycopg
import pytest
from psycopg import sql

from nora.domain.media import MediaBlob
from nora.domain.models import NormalizedMessage
from nora.infra.sql.engine import create_sql_engine
from tests.conftest import _pg_database
from tests.fixtures.legacy_projection import ProjectingRecordStore
from tests.infra.pg_baseline import PgBaseline


def _row_and_sequence_state(conn):
    tables = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    ).fetchall()
    rows = {
        table: conn.execute(sql.SQL(
            "SELECT to_jsonb(t)::text FROM {} t ORDER BY 1"
        ).format(sql.Identifier(table))).fetchall()
        for (table,) in tables
    }
    sequences = conn.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
        "AND relkind = 'S' ORDER BY relname"
    ).fetchall()
    states = {
        name: conn.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(
            sql.Identifier(name)
        )).fetchone()
        for (name,) in sequences
    }
    return rows, states


@pytest.fixture(scope="module")
def record_template_state(pg_admin, pg_template):
    with psycopg.connect(pg_admin.dsn(pg_template)) as conn:
        return _row_and_sequence_state(conn)


def test_shared_postgres_data_is_in_memory_and_non_durable(_pg_container, pg_admin):
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db)) as conn:
        settings = conn.execute(
            "SELECT current_setting('fsync'), current_setting('synchronous_commit'), "
            "current_setting('full_page_writes'), current_setting('max_wal_size'), "
            "current_setting('data_directory')"
        ).fetchone()
    assert settings is not None
    fsync, synchronous_commit, full_page_writes, max_wal_size, data_directory = settings
    filesystem = _pg_container.get_wrapped_container().exec_run(
        ["stat", "-f", "-c", "%T", data_directory]
    )
    assert filesystem.exit_code == 0, filesystem.output
    observed = (
        fsync, synchronous_commit, full_page_writes, max_wal_size, filesystem.output.strip(),
    )
    assert observed == ("off", "off", "off", "128MB", b"tmpfs")


@pytest.mark.parametrize("attempt", [0, 1])
async def test_record_reuse_resets_committed_state(
    record_pg_url, pg_module_url, pg_admin, record_template_state, attempt,
):
    assert record_pg_url == pg_module_url
    dsn = pg_admin.dsn(record_pg_url.rsplit('/', 1)[1])
    with psycopg.connect(dsn) as conn:
        # Catalogue-wide observation, independent of the reset's table list.
        assert _row_and_sequence_state(conn) == record_template_state
        assert conn.execute("SELECT current_setting('nora.row_history', true)").fetchone() != (
            'off',
        )
    message = NormalizedMessage(
        "signal", "generated-room", "group", "generated-sender", "Generated", attempt,
        "generated record", {},
        media_blobs=(MediaBlob(sha256='a' * 64, media_type='image/png', size=1, filename=None),),
    )
    store = ProjectingRecordStore(create_sql_engine(record_pg_url))
    try:
        assert await store.append(message=message, person_id="generated-person") == 1
        await store.append_edit(message_id=1, message=message)
    finally:
        await store.aclose()
    # Separate connection sees committed rows, projection and history: no outer rollback.
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM messages").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM message_edit").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM memory_node").fetchone()[0] > 1
        assert conn.execute("SELECT count(*) FROM memory_edge").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM row_history").fetchone()[0] > 0
        conn.execute(
            "INSERT INTO memory_projection_queue (kind, source_id, last_error) "
            "VALUES ('message', 'generated-retry', 'generated failure')"
        )


def test_module_clone_isolation_and_exception_cleanup(pg_admin, pg_template):
    def connect(url):
        return psycopg.connect(pg_admin.dsn(url.rsplit('/', 1)[1]), autocommit=True)

    with psycopg.connect(pg_admin.dsn(pg_template)) as template:
        seeds = template.execute("SELECT * FROM memory_index_state").fetchall()
        version = template.execute("SELECT version_num FROM alembic_version").fetchone()
    assert seeds and version
    urls = []
    with (
        pytest.raises(RuntimeError, match="generated failure"),
        _pg_database(pg_admin, pg_template) as first,
    ):
        urls.append(first)
        with connect(first) as conn:
            assert conn.execute("SELECT * FROM memory_index_state").fetchall() == seeds
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == version
            conn.execute("CREATE TABLE generated_isolation (id bigserial PRIMARY KEY)")
            assert conn.execute(
                "INSERT INTO generated_isolation DEFAULT VALUES RETURNING id"
            ).fetchone() == (1,)
            conn.execute("SELECT pg_advisory_lock(472)")
        # Separate connection sees committed state; no outer rollback hides commits.
        with connect(first) as conn:
            assert conn.execute("SELECT count(*) FROM generated_isolation").fetchone() == (1,)
        with _pg_database(pg_admin, pg_template) as second:
            urls.append(second)
            assert first != second
            with connect(second) as conn:
                assert conn.execute(
                    "SELECT to_regclass('generated_isolation')"
                ).fetchone() == (None,)
                assert conn.execute("SELECT * FROM memory_index_state").fetchall() == seeds
        straggler = connect(first)
        assert straggler.execute("SELECT 1").fetchone() == (1,)
        raise RuntimeError("generated failure")
    try:
        with pytest.raises(psycopg.OperationalError):
            straggler.execute("SELECT 1")
    finally:
        straggler.close()
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db)) as admin:
        names = [url.rsplit('/', 1)[1] for url in urls]
        assert admin.execute(
            "SELECT datname FROM pg_database WHERE datname = ANY(%s)", (names,)
        ).fetchall() == []
        assert admin.execute(
            "SELECT datname FROM pg_database WHERE datname = %s", (pg_template,)
        ).fetchone() == (pg_template,)


def test_complete_reset_restores_seeds_history_and_rolled_back_sequences(pg_admin, pg_template):
    with psycopg.connect(pg_admin.dsn(pg_template)) as conn:
        baseline = PgBaseline.capture(conn)
        expected = _row_and_sequence_state(conn)
    with _pg_database(pg_admin, pg_template) as url:
        dsn = pg_admin.dsn(url.rsplit('/', 1)[1])
        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE memory_index_state SET status = 'building'")
            conn.execute(
                "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
                "VALUES ('signal', 'generated-reset-room', 1000)"
            )
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM row_history").fetchone()[0] > 0
            conn.execute("SELECT nextval('messages_id_seq')")
            conn.rollback()
        with psycopg.connect(dsn) as conn:
            assert baseline.reset(conn) > 0
        with psycopg.connect(dsn) as conn:
            assert _row_and_sequence_state(conn) == expected
            assert conn.execute("SELECT current_setting('nora.row_history', true)").fetchone() != (
                'off',
            )
            # No new physical table files or reset DDL for an already-clean DB.
            assert baseline.reset(conn) == 0


def test_reset_rejects_live_connections_and_schema_changes(pg_admin, pg_template):
    with psycopg.connect(pg_admin.dsn(pg_template)) as conn:
        baseline = PgBaseline.capture(conn)
    with _pg_database(pg_admin, pg_template) as url:
        dsn = pg_admin.dsn(url.rsplit('/', 1)[1])
        with psycopg.connect(dsn) as live, psycopg.connect(dsn) as reset:
            assert live.execute("SELECT 1").fetchone() == (1,)
            with pytest.raises(RuntimeError, match="test-owned connections"):
                baseline.reset(reset)
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE generated_reset_drift (id bigint)")
        with (
            psycopg.connect(dsn) as conn,
            pytest.raises(RuntimeError, match="schema changed"),
        ):
            baseline.reset(conn)


def test_empty_database_is_actually_unmigrated(empty_pg_url, pg_admin):
    with psycopg.connect(pg_admin.dsn(empty_pg_url.rsplit('/', 1)[1])) as conn:
        assert conn.execute("SELECT current_database()").fetchone()[0].startswith('t_')
        assert conn.execute("SELECT to_regclass('public.alembic_version')").fetchone() == (None,)
        assert conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        ).fetchone() == (0,)


def test_reset_does_not_mistake_autovacuum_for_a_test_connection(pg_admin, pg_template):
    maintenance = pg_admin.dsn(pg_admin.maintenance_db)
    with psycopg.connect(maintenance, autocommit=True) as admin:
        prior = admin.execute("SHOW autovacuum_naptime").fetchone()[0]
        # Only this worker's disposable server; make the real background owner observable.
        admin.execute("ALTER SYSTEM SET autovacuum_naptime = '1s'")
        admin.execute("SELECT pg_reload_conf()")
    try:
        with _pg_database(pg_admin, pg_template) as url:
            dsn = pg_admin.dsn(url.rsplit('/', 1)[1])
            with psycopg.connect(dsn) as conn:
                conn.execute(
                    "CREATE TABLE generated_vacuum (id bigint) WITH ("
                    "autovacuum_vacuum_threshold=0, autovacuum_vacuum_scale_factor=0, "
                    "autovacuum_vacuum_cost_delay=100, autovacuum_vacuum_cost_limit=1)"
                )
            with psycopg.connect(dsn) as conn:
                baseline = PgBaseline.capture(conn)
                conn.execute("INSERT INTO generated_vacuum SELECT generate_series(1, 10000)")
                conn.execute("DELETE FROM generated_vacuum")
            with psycopg.connect(dsn) as conn:
                deadline = time.monotonic() + 20
                while True:
                    conn.execute("SELECT pg_stat_clear_snapshot()")
                    observed = conn.execute(
                        "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
                        "AND backend_type = 'autovacuum worker'"
                    ).fetchall()
                    if observed:
                        break
                    assert time.monotonic() < deadline, "Real autovacuum worker was not observed"
                    conn.commit()
                    time.sleep(0.1)
                # Positive control above: a real server worker is alive at the reset boundary.
                assert baseline.reset(conn) == 0
    finally:
        with psycopg.connect(maintenance, autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER SYSTEM SET autovacuum_naptime = {}").format(
                sql.Literal(prior)
            ))
            admin.execute("SELECT pg_reload_conf()")
