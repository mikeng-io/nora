"""The PostgreSQL servers tests run on: one shared by the machine, or one of a run's own.

A run is one pytest process. On the shared server it holds an advisory lock for its
lifetime and puts its token in the name of every database it makes, so a later run can
tell a killed run's databases from a live one's: the lock goes when the process does.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import secrets
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from docker.errors import NotFound
from psycopg import errors, sql
from testcontainers.core.docker_client import DockerClient
from testcontainers.postgres import PostgresContainer

from scripts.instance.postgres import GROUPS
from tests.infra.postgres_guard import UPKEEP, SharedServerGuard

ROOT = Path(__file__).resolve().parents[2]
DATA = "/var/lib/postgresql"
SETTINGS = (
    "postgres", "-c", "fsync=off", "-c", "synchronous_commit=off",
    "-c", "full_page_writes=off", "-c", "max_wal_size=128MB",
)
#: Many runs at once: more connections, and room for each run's databases.
SHARED_SETTINGS = (*SETTINGS, "-c", "max_connections=500")
SHARED_LIMITS = {"tmpfs": {DATA: "size=8g"}, "shm_size": "1g"}
USER = DATABASE = "test"
PASSWORD = "test"  # noqa: S105 — a throwaway server on loopback
#: Not `localhost`, which is `::1` first: nobody listens there, and a socket that happens to be
#: given the server's port as its own then connects to itself.
LOOPBACK = "127.0.0.1"

_LABEL = "nora.test-postgres"
_RUN = f"{UPKEEP}run"
# Resolved at import: a test may patch HOME before the first database is asked for.
_MACHINE_LOCK = Path.home() / ".cache" / "nora-test-postgres.lock"
_RUN_LOCKS = 0x4E4F5241
_TEMPLATE_LOCKS = 0x4E4F5242
_READY_SECONDS = 90
_TEMPLATE_UNUSED_SECONDS = 2 * 60 * 60
#: A database a test named itself carries no token; only age and disuse can retire it.
_UNNAMED_UNUSED_SECONDS = 6 * 60 * 60
_OWNED = re.compile(r"t_([0-9a-f]{8})_")


@dataclass(frozen=True)
class PgAdmin:
    host: str
    port: int
    user: str
    password: str
    maintenance_db: str
    container_id: str
    run: str

    def dsn(self, dbname: str) -> str:
        return (
            f"host={self.host} port={self.port} user={self.user} "
            f"password={self.password} dbname={dbname}"
        )

    def url(self, dbname: str) -> str:
        return (
            f"postgresql+asyncpg://{self.user}:{self.password}@{self.host}:{self.port}/{dbname}"
        )

    def database_name(self) -> str:
        # 34 characters: the eval sandboxes add a suffix, and Postgres cuts a name at 63.
        return f"t_{self.run}_{uuid.uuid4().hex[:23]}"


@dataclass(frozen=True)
class SharedPostgres:
    """The machine's server, with the part of `PostgresContainer` the fixtures use."""

    container: Any
    host: str
    port: int
    started: bool
    shared = True
    username = USER
    password = PASSWORD
    dbname = DATABASE

    def get_wrapped_container(self) -> Any:
        return self.container

    def get_container_host_ip(self) -> str:
        return self.host

    def get_exposed_port(self, port: int) -> int:
        return self.port


def _lock_key(token: str) -> int:
    return int.from_bytes(bytes.fromhex(token[:8]), signed=True)


@contextmanager
def _machine_lock() -> Iterator[None]:
    _MACHINE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with _MACHINE_LOCK.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _connect(container: Any, host: str, port: int) -> psycopg.Connection:
    deadline = time.monotonic() + _READY_SECONDS
    while True:
        try:
            return psycopg.connect(
                host=host, port=port, user=USER, password=PASSWORD, dbname=DATABASE,
                application_name=_RUN, autocommit=True, connect_timeout=5,
                options="-c lock_timeout=180s",
            )
        except psycopg.OperationalError as exc:
            container.reload()
            if container.status != "running" or time.monotonic() > deadline:
                raise RuntimeError(
                    f"Shared test PostgreSQL {container.name} is {container.status} and refuses "
                    f"connections; `docker rm -f {container.name}` lets the next run start "
                    f"another: {container.logs(tail=5).decode(errors='replace')}"
                ) from exc
            time.sleep(0.1)


def _remove_unused_servers(client: Any, name: str) -> None:
    """Remove servers of another image or settings that no run holds."""
    for other in client.containers.list(all=True, filters={"label": _LABEL}):
        if other.name == name:
            continue
        if other.status == "running":
            runs = other.exec_run([
                "psql", "-U", USER, "-tAc",
                f"SELECT count(*) FROM pg_stat_activity WHERE application_name = '{_RUN}'",  # noqa: S608 — a constant
            ])
            if runs.exit_code != 0 or runs.output.strip() != b"0":
                continue
        other.remove(force=True)


def join_shared_server(image: str, run: str) -> tuple[SharedPostgres, psycopg.Connection]:
    """Start or join this machine's server; the connection holds the run's place on it."""
    docker = DockerClient()
    settings = repr((image, SHARED_SETTINGS, SHARED_LIMITS))
    name = f"nora-test-postgres-{hashlib.sha256(settings.encode()).hexdigest()[:12]}"
    with _machine_lock():
        try:
            container = docker.client.containers.get(name)
        except NotFound:
            container = None
        if container is not None and container.status != "running":
            container.remove(force=True)  # its data was in memory and is gone
            container = None
        started = container is None
        if container is None:
            _remove_unused_servers(docker.client, name)
            container = docker.client.containers.run(
                image, list(SHARED_SETTINGS), name=name, detach=True, labels={_LABEL: ""},
                environment={"POSTGRES_USER": USER, "POSTGRES_PASSWORD": PASSWORD,
                             "POSTGRES_DB": DATABASE},
                # Loopback only: unlike a run's own server, this one outlives the run.
                ports={"5432/tcp": (LOOPBACK, None)}, **SHARED_LIMITS,
            )
            container.reload()
        port = int(container.ports["5432/tcp"][0]["HostPort"])
        connection = _connect(container, LOOPBACK, port)
        # Two databases migrated at once would wait for each other's, longer than a migration may.
        for role in GROUPS:
            with suppress(errors.DuplicateObject):
                connection.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        connection.execute("SELECT pg_advisory_lock(%s, %s)", (_RUN_LOCKS, _lock_key(run)))
        sweep(connection)
    return SharedPostgres(container, LOOPBACK, port, started), connection


def _drop(connection: psycopg.Connection, name: str, *, force: bool = True) -> None:
    statement = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
    connection.execute(statement + sql.SQL(" WITH (FORCE)") if force else statement)


def sweep(connection: psycopg.Connection) -> None:
    """Drop what killed runs left behind, and templates nothing has used for a while."""
    rows = connection.execute(
        "SELECT datname, shobj_description(oid, 'pg_database'), extract(epoch FROM now() - "
        "(pg_stat_file('base/' || oid || '/PG_VERSION', true)).modification), "
        "EXISTS (SELECT FROM pg_stat_activity a WHERE a.datid = d.oid) "
        "FROM pg_database d WHERE NOT datistemplate "
        "AND datname NOT IN (current_database(), 'postgres')"
    ).fetchall()
    for name, used_at, age, connected in rows:
        if owned := _OWNED.match(name):
            # Read, not tried: a run could always take its own lock again.
            held = connection.execute(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND classid = %s::bigint::oid AND objid = %s::bigint::oid)",
                (_RUN_LOCKS, _lock_key(owned[1]) & 0xFFFFFFFF),
            ).fetchone()
            if held == (False,):
                _drop(connection, name)
        elif name.startswith("tpl_"):
            unused = time.time() - float(used_at) if used_at else age or 0
            if unused > _TEMPLATE_UNUSED_SECONDS:
                _drop(connection, name)
        elif not connected and age is not None and age > _UNNAMED_UNUSED_SECONDS:
            try:
                _drop(connection, name, force=False)
            except errors.ObjectInUse:
                continue


def source_key(root: Path = ROOT) -> str:
    """Name the code a template is built by; any change to Nora's code names another."""
    # A hosted checkout is its commit. Reading the sources there would record every one of
    # them as an input of every database test (docs/engineering/test-selection.md).
    if os.environ.get("CI") and (commit := os.environ.get("GITHUB_SHA")):
        return hashlib.sha256(commit.encode()).hexdigest()[:24]
    digest = hashlib.sha256((root / "uv.lock").read_bytes() + Path(__file__).read_bytes())
    migrations = root / "nora/infra/sql"
    files = {*(root / "nora").rglob("*.py"),
             *(path for path in migrations.rglob("*")
               if path.is_file() and "__pycache__" not in path.parts)}
    for path in sorted(files):
        content = path.read_bytes()
        digest.update(f"\0{path.relative_to(root).as_posix()}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()[:24]


def _migrate(admin: PgAdmin, name: str) -> None:
    from nora.infra.sql.migrations_runner import run_migrations

    run_migrations(admin.url(name))


def shared_template(connection: psycopg.Connection, admin: PgAdmin, key: str) -> str:
    """The machine's migrated database for `key`, built by the first run that needs it."""
    name, building = f"tpl_{key}", f"tplbuild_{key}"
    lock = (_TEMPLATE_LOCKS, _lock_key(key))
    connection.execute("SELECT pg_advisory_lock(%s, %s)", lock)
    try:
        found = connection.execute(
            "SELECT EXISTS (SELECT FROM pg_database WHERE datname = %s)", (name,)).fetchone()
        if found == (False,):
            _drop(connection, building)
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(building)))
            _migrate(admin, building)
            # Postgres copies only a database nobody is connected to. The name appears last,
            # so a build that died is never mistaken for a template.
            connection.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(
                sql.Identifier(building)))
            connection.execute(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = %s", (building,))
            connection.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                sql.Identifier(building), sql.Identifier(name)))
        connection.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
            sql.Identifier(name), sql.Literal(str(int(time.time())))))
    finally:
        connection.execute("SELECT pg_advisory_unlock(%s, %s)", lock)
    return name


def copy_database(connection: psycopg.Connection, name: str, template: str) -> None:
    # FILE_COPY: in memory it beats writing each block to the log.
    connection.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {} STRATEGY file_copy").format(
        sql.Identifier(name), sql.Identifier(template)))


class PgServers:
    """The servers one run uses, each joined or started when a test first needs it."""

    def __init__(self, image: str) -> None:
        self._image = image
        self.run = secrets.token_hex(4)
        self._own: PostgresContainer | None = None
        self._shared: tuple[SharedPostgres, psycopg.Connection] | None = None
        self._templates: dict[str, str] = {}
        self.guard: SharedServerGuard | None = None

    def own(self) -> PostgresContainer:
        if self._own is None:
            container = (
                PostgresContainer(self._image, username=USER, password=PASSWORD,
                                  dbname=DATABASE, driver="psycopg")
                # The most it may hold, not what it takes: twelve million rows for the largest
                # measurement of `test_graph_query_wall_time`, under 200 MB for the others.
                .with_tmpfs_mount(DATA, "size=6g")
                .with_command(list(SETTINGS))
            )
            self._own = container.start()
        return self._own

    def admin(self, container: SharedPostgres | PostgresContainer) -> PgAdmin:
        return PgAdmin(
            host=container.get_container_host_ip(), port=int(container.get_exposed_port(5432)),
            user=container.username, password=container.password,
            maintenance_db=container.dbname, container_id=container.get_wrapped_container().id,
            run=self.run,
        )

    def shared(self) -> SharedPostgres:
        if self._shared is None:
            self._shared = join_shared_server(self._image, self.run)
            self.guard = SharedServerGuard(self._shared[0].port)
            self.guard.install()
        return self._shared[0]

    def template(self, admin: PgAdmin) -> str:
        """This run's own migrated database on `admin`'s server, for copying and reading."""
        if (known := self._templates.get(admin.container_id)) is not None:
            return known
        name = admin.database_name()
        if self._shared is not None and self._shared[0].container.id == admin.container_id:
            connection = self._shared[1]
            copy_database(connection, name, shared_template(connection, admin, source_key()))
        else:
            with psycopg.connect(admin.dsn(admin.maintenance_db), autocommit=True) as conn:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            _migrate(admin, name)
        self._templates[admin.container_id] = name
        return name

    def close(self) -> None:
        if self.guard is not None:
            self.guard.remove()
        try:
            if self._shared is not None:
                shared, connection = self._shared
                with connection:
                    if (name := self._templates.get(shared.container.id)) is not None:
                        _drop(connection, name)
        finally:
            if self._own is not None:
                self._own.stop()


#: This run's servers, set when pytest starts: also for what a test starts by a plain call.
this_run: PgServers
