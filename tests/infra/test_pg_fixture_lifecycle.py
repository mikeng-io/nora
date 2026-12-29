"""The shared test server keeps runs apart, reuses only a current template and cleans up."""

import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from scripts.instance.postgres import GROUPS
from tests.conftest import _pg_database
from tests.infra import postgres_servers as servers
from tests.infra.postgres_guard import UPKEEP, refusal

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def admin(pg_admin):
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True,
                         application_name=f"{UPKEEP}lifecycle") as conn:
        yield conn


def _exists(conn, name):
    return conn.execute(
        "SELECT EXISTS (SELECT FROM pg_database WHERE datname = %s)", (name,)).fetchone()[0]


def _create(conn, name):
    conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def test_shared_postgres_data_is_in_memory_and_non_durable(admin):
    settings = admin.execute(
        "SELECT current_setting('fsync'), current_setting('synchronous_commit'), "
        "current_setting('full_page_writes'), current_setting('max_wal_size'), "
        "current_setting('data_directory'), pg_read_file('/proc/mounts')"
    ).fetchone()
    assert settings[:4] == ("off", "off", "off", "128MB")
    mounts = [line.split()[1:3] for line in settings[5].splitlines()]
    assert [servers.DATA, "tmpfs"] in mounts and settings[4].startswith(servers.DATA + "/")


def test_the_shared_server_listens_on_loopback_only(_pg_container):
    bindings = _pg_container.get_wrapped_container().attrs["NetworkSettings"]["Ports"]["5432/tcp"]
    assert {binding["HostIp"] for binding in bindings} == {"127.0.0.1"}


def test_no_migration_makes_a_group_that_two_databases_would_wait_for(admin):
    making = [text for path in (ROOT / "nora/infra/sql/migrations/versions").glob("*.py")
              if "CREATE ROLE" in (text := path.read_text(encoding="utf-8"))]
    named = {name for text in making
             for name in re.findall(r"""(?:["']|CREATE ROLE )(nora_\w+)(?=["' ;])""", text)}
    assert named and named <= set(GROUPS)
    there = admin.execute("SELECT rolname FROM pg_roles WHERE NOT rolcanlogin").fetchall()
    assert named <= {name for (name,) in there}


@pytest.mark.parametrize("attempt", [0, 1])
def test_a_test_sees_nothing_another_committed(clean_pg_url, pg_admin, pg_template, attempt):
    with (
        psycopg.connect(pg_admin.dsn(clean_pg_url.rsplit("/", 1)[1])) as conn,
        psycopg.connect(pg_admin.dsn(pg_template)) as template,
    ):
        for table in ("tag_debounce_state", "row_history", "alembic_version"):
            query = sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(
                sql.Identifier(table))
            assert conn.execute(query).fetchall() == template.execute(query).fetchall()
        assert conn.execute("SELECT nextval('messages_id_seq')").fetchone() == (1,)
        assert conn.execute("SELECT to_regclass('generated_table')").fetchone() == (None,)
        conn.execute("CREATE TABLE generated_table (id bigint)")
        conn.execute(
            "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
            "VALUES ('signal', 'generated-room', 1000)")


def test_a_database_goes_with_its_open_connections_when_its_owner_raises(
    pg_admin, pg_template, admin,
):
    with (
        pytest.raises(RuntimeError, match="generated failure"),
        _pg_database(pg_admin, pg_template) as url,
    ):
        name = url.rsplit("/", 1)[1]
        straggler = psycopg.connect(pg_admin.dsn(name), autocommit=True)
        assert _exists(admin, name)
        raise RuntimeError("generated failure")
    with straggler, pytest.raises(psycopg.OperationalError):
        straggler.execute("SELECT 1")
    assert not _exists(admin, name)


def test_empty_database_is_actually_unmigrated(empty_pg_url, pg_admin):
    with psycopg.connect(pg_admin.dsn(empty_pg_url.rsplit("/", 1)[1])) as conn:
        assert conn.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone() == (0,)


_JOIN = """
import sys
from tests.infra.postgres_servers import PgAdmin, PgServers
servers = PgServers(sys.argv[1])
server = servers.shared()
admin = PgAdmin(server.host, server.port, server.username, server.password,
                server.dbname, server.container.id, servers.run)
print(server.container.id, server.started, servers.template(admin), flush=True)
sys.stdin.read()
servers.close()
"""


def _another_run(image):
    run = subprocess.Popen(  # noqa: S603 — this interpreter, a generated second run
        [sys.executable, "-W", "ignore", "-c", _JOIN, image], cwd=ROOT, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    line = run.stdout.readline().split()
    assert len(line) == 3, line
    return run, line


def test_a_second_run_joins_and_only_a_killed_run_is_swept(pg_admin, _pg_container, admin):
    image = _pg_container.get_wrapped_container().attrs["Config"]["Image"]
    run, (container, started, database) = _another_run(image)
    try:
        assert (container, started) == (pg_admin.container_id, "False")
        servers.sweep(admin)
        assert _exists(admin, database), "a live run's database was swept"
        run.kill()
        run.wait(timeout=10)
        deadline = time.monotonic() + 20
        while _exists(admin, database):
            assert time.monotonic() < deadline, "a killed run's database was kept"
            servers.sweep(admin)
            time.sleep(0.1)
    finally:
        run.kill()
        run.communicate()


def test_a_run_that_ends_drops_its_template(_pg_container, admin):
    image = _pg_container.get_wrapped_container().attrs["Config"]["Image"]
    run, (_, _, database) = _another_run(image)
    assert _exists(admin, database)
    run.communicate(input="", timeout=30)
    assert run.returncode == 0
    assert not _exists(admin, database)


def test_the_sweep_retires_an_unused_template_and_keeps_a_used_one(admin):
    mark = uuid.uuid4().hex
    names = {f"tpl_{mark}_old": time.time() - servers._TEMPLATE_UNUSED_SECONDS - 60,
             f"tpl_{mark}_new": time.time()}
    try:
        for name, used_at in names.items():
            _create(admin, name)
            admin.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                sql.Identifier(name), sql.Literal(str(int(used_at)))))
        servers.sweep(admin)
        assert [_exists(admin, name) for name in names] == [False, True]
    finally:
        for name in names:
            servers._drop(admin, name)


def test_a_build_that_died_is_never_taken_for_a_template(pg_admin, admin, monkeypatch):
    key = uuid.uuid4().hex[:24]
    built = []

    def migrate(_admin, name):
        built.append(name)
        if len(built) == 1:
            raise RuntimeError("generated failure")

    monkeypatch.setattr(servers, "_migrate", migrate)
    try:
        with pytest.raises(RuntimeError, match="generated failure"):
            servers.shared_template(admin, pg_admin, key)
        assert not _exists(admin, f"tpl_{key}")
        for _ in range(2):
            assert servers.shared_template(admin, pg_admin, key) == f"tpl_{key}"
        assert len(built) == 2, "the second use builds; the third reuses"
    finally:
        servers._drop(admin, f"tpl_{key}")
        servers._drop(admin, f"tplbuild_{key}")


def test_the_template_key_follows_the_code_that_builds_it(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    versions = tmp_path / "nora/infra/sql/migrations/versions"
    versions.mkdir(parents=True)
    (tmp_path / "uv.lock").write_text("generated")
    files = [versions / "0001_generated.py", versions / "0001_generated.sql",
             tmp_path / "nora/policy.py", tmp_path / "uv.lock"]
    for path in files:
        path.write_text("before")
    keys = [servers.source_key(tmp_path)]
    assert servers.source_key(tmp_path) == keys[0]
    for path in files:
        path.write_text("after!")
        keys.append(servers.source_key(tmp_path))
    files[0].rename(versions / "0002_generated.py")
    keys.append(servers.source_key(tmp_path))
    assert len(set(keys)) == len(keys)


def test_a_server_that_stops_answering_is_an_error(monkeypatch):
    class Stopped:
        name, status = "generated", "exited"

        def reload(self):
            pass

        def logs(self, tail):
            return b"generated crash"

    def refuse(**_kwargs):
        raise psycopg.OperationalError("refused")

    monkeypatch.setattr(servers.psycopg, "connect", refuse)
    with pytest.raises(RuntimeError, match=r"generated is exited .*generated crash"):
        servers._connect(Stopped(), "localhost", 1)


@pytest.mark.parametrize("statement", [
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted",
    "SELECT 1 FROM pg_locks WHERE classid = hashtext(:ns)::oid AND pid <> pg_backend_pid()",
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = :name",
    "SELECT datname FROM pg_database",
    "SELECT datname FROM pg_database WHERE starts_with(datname, 'nora_e6_')",
    "SELECT datname FROM pg_database WHERE datname LIKE 'nora_e6_%'",
    "SELECT pid FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0",
    "SELECT count(*) FROM pg_locks -- not current_database()",
    "/* generated */ CREATE DATABASE generated_eval",
    "SELECT wal_bytes FROM pg_stat_wal",
    "ALTER SYSTEM SET autovacuum_naptime = '1s'",
    'CREATE DATABASE "generated_eval"',
    "CREATE ROLE reader LOGIN",
])
def test_a_statement_about_the_whole_server_is_refused(statement):
    assert refusal(statement)


@pytest.mark.parametrize("statement", [
    "SELECT 1 FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'",
    "SELECT 1 FROM pg_locks WHERE database = "
    "(SELECT oid FROM pg_database WHERE datname = current_database())",
    "SELECT pid FROM pg_stat_activity WHERE :held = ANY(pg_blocking_pids(pid))",
    "SELECT pid FROM pg_locks WHERE $1::INTEGER = ANY(pg_blocking_pids(pid))",
    "SELECT 1 FROM pg_database WHERE datname = :name",
    "SELECT datname FROM pg_database WHERE datname ~ :pattern",
    'CREATE DATABASE "t_0a1b2c3d_generated" TEMPLATE "t_0a1b2c3d_template"',
    "SELECT 1",
])
def test_a_statement_about_one_database_or_backend_is_allowed(statement):
    assert refusal(statement) is None


_GUARDED = """
import asyncpg, psycopg, pytest, sqlalchemy as sa
from nora.infra.sql.engine import create_sql_engine, create_sync_engine, sync_url_for

WIDE = "SELECT count(*) FROM pg_stat_activity"

async def through_the_engine(url):
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.scalar(sa.text(WIDE))
    finally:
        await engine.dispose()

async def through_the_sync_engine(url):
    engine = create_sync_engine(sync_url_for(url))
    try:
        with engine.connect() as conn:
            conn.scalar(sa.text(WIDE))
    finally:
        engine.dispose()

async def through_psycopg(url):
    with psycopg.connect(url.replace("+asyncpg", "")) as conn:
        conn.execute(WIDE)

async def through_a_server_cursor(url):
    with psycopg.connect(url.replace("+asyncpg", "")) as conn, conn.cursor(name="wide") as cur:
        cur.execute(WIDE)

async def through_asyncpg(url):
    conn = await asyncpg.connect(url.replace("+asyncpg", ""))
    try:
        await conn.fetch(WIDE)
    finally:
        await conn.close()

@pytest.mark.parametrize("read", [
    through_the_engine, through_the_sync_engine, through_psycopg,
    through_a_server_cursor, through_asyncpg])
async def test_swallowed(clean_pg_url, read):
    try:
        await read(clean_pg_url)
    except Exception:
        pass

async def test_the_next_test_is_not_blamed(clean_pg_url):
    pass
"""


def test_a_refusal_fails_the_test_through_every_driver_even_when_swallowed(tmp_path):
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nasyncio_mode = auto\nmarkers = own_postgres: generated\n")
    for mark, expected in (("", "6 passed, 5 errors in"),
                           ("\npytestmark = pytest.mark.own_postgres\n", "6 passed in")):
        (tmp_path / "test_generated.py").write_text(_GUARDED + mark)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-W", "ignore", "-p", "no:cacheprovider",
             "-p", "tests.conftest"], cwd=tmp_path, capture_output=True, text=True, timeout=90,
            env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""})
        assert expected in run.stdout, run.stdout[-3000:] + run.stderr[-1000:]
