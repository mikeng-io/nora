"""The one place a PostgreSQL connection is made: the async engines, the synchronous engine that
migrations use, and the change listener's own connection.

An address that says `sslmode=verify-full` makes the server prove its certificate and name on each
of them. The read-only engine's guarantee is enforced by Postgres, not by its caller.
"""

from __future__ import annotations

import asyncio
import os
import ssl
import weakref
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships no type stubs
import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

#: No query is compiled before it runs. The graph's reads branch over every source table, so
#: Postgres costs a large one high enough to compile it, which takes seconds and ignores a cancel.
_SESSION = {"jit": "off"}

#: What the driver raises while rows stream in, which SQLAlchemy does not make its own error.
DRIVER_FAULTS: tuple[type[Exception], ...] = (asyncpg.PostgresError, asyncpg.InterfaceError)

#: The system's list on Debian, Ubuntu and Alpine, and on Red Hat. A Python that was not built for
#: the system may look for it elsewhere.
_SYSTEM_AUTHORITIES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


@dataclass
class _Pieces:
    """How many pieces of work are under way, and the open connections that wait in the pool."""

    running: int = 0
    idle: set[Any] = field(default_factory=set)  # `ConnectionPoolEntry`, typed as read-only

    def _taken(self, _connection: Any, entry: sa.pool.ConnectionPoolEntry, _proxy: Any) -> None:
        self.idle.discard(entry)

    def _returned(self, _connection: Any, entry: sa.pool.ConnectionPoolEntry,
                  state: sa.pool.PoolResetState) -> None:
        """Close it unless work is under way; its pool entry opens a new one when next used."""
        # Heard at the pool's reset: a close cancelled here still gives the place back. At its
        # checkin the place was lost.
        if state.terminate_only:  # detached or collected: the pool ends it by itself
            return
        if self.running:
            self.idle.add(entry)
        else:
            entry.invalidate()

    async def _close_idle(self) -> None:
        """Emptied before anything waits, so whoever takes an entry meanwhile opens a new one."""
        closing = [entry.driver_connection for entry in self.idle if entry.dbapi_connection]
        for entry in self.idle:
            entry.dbapi_connection = None
        self.idle.clear()
        try:
            await asyncio.gather(*(conn.close(timeout=_CLOSE_SECONDS) for conn in closing),
                                 return_exceptions=True)
        finally:
            for conn in closing:
                if not conn.is_closed():  # cancelled before it had begun to close
                    conn.terminate()


#: Engines made without `keep_connections`.
_PIECES: weakref.WeakKeyDictionary[sa.Engine, _Pieces] = weakref.WeakKeyDictionary()
_CLOSE_SECONDS = 2.0


class DatabaseRefusedError(ValueError):
    """The database is not used as it is; the message says what to change and quotes no address."""


def _after_login(url: str, address: URL) -> str:
    """The address's text behind its user and password, by the rules `make_url` reads them with."""
    rest = url.partition("://")[2]
    if address.password is not None:
        rest = rest.partition(":")[2]
    return rest if address.username is None else rest.partition("@")[2]


def _parsed(url: str) -> tuple[URL, dict[str, Any]]:
    """The address and the parameters it names, or fixed words: a driver's own would quote it."""
    try:
        address = make_url(url)
    except (ArgumentError, ValueError):
        raise DatabaseRefusedError("the database address cannot be read; "
                                   "it is postgresql+asyncpg://user:password@host:port/name"
                                   ) from None
    rest = _after_login(url, address)
    if "@" in rest or "#" in rest or not 0 < (address.port or 5432) < 65536:
        raise DatabaseRefusedError("the database address has a port out of range, or an @ or # "
                                   "that must be written %40 or %23")
    # Parsing drops a parameter whose value is empty, so those are read from the text.
    named = {**dict(parse_qsl(rest.partition("?")[2], keep_blank_values=True)), **address.query}
    return address, {name.lower(): value for name, value in named.items()}


def _system_authorities() -> str | None:
    """The file of the system's authorities. One the environment names is never replaced."""
    paths = ssl.get_default_verify_paths()
    if paths.cafile or os.environ.get(paths.openssl_cafile_env):
        return paths.cafile
    return next((path for path in _SYSTEM_AUTHORITIES if os.path.exists(path)), None)


def database_address(url: str) -> URL:
    """Parse a database address. One that names `sslmode` must say `verify-full`; its authorities
    are the `sslrootcert` file, else the system's. Anything weaker is refused, never used."""
    address, named = _parsed(url)
    if "ssl" in named:
        raise DatabaseRefusedError("write sslmode=verify-full in the database address, not ssl=")
    if not {"sslmode", "sslrootcert"} & named.keys():
        return address
    if address.query.get("sslmode") != "verify-full":
        raise DatabaseRefusedError(
            "the database address must say sslmode=verify-full, or name no sslmode")
    if not address.host or address.host.startswith("/") or "host" in named:
        raise DatabaseRefusedError(
            "sslmode=verify-full needs one server name in the database address")
    authorities = named.get("sslrootcert", "system")
    if authorities == "system":
        # Resolved here because the libpq that psycopg bundles looks in a folder of its own.
        authorities = _system_authorities()
    if not isinstance(authorities, str) or not authorities:
        raise DatabaseRefusedError("no certificate authorities found; name one file in sslrootcert")
    return address.update_query_dict({"sslrootcert": authorities})


def _async_engine(url: str, session: Mapping[str, str], **options: Any) -> AsyncEngine:
    address = database_address(url)
    # An error's text is read by logs, traces and models, so it never lists the bound values.
    engine = create_async_engine(
        url, connect_args={"server_settings": {**_SESSION, **session}}, hide_parameters=True,
        **options)
    if "sslmode" in address.query:
        proof = ssl.create_default_context(cafile=str(address.query["sslrootcert"]))

        # The engine's URL keeps the check, because an address is also taken back from it. asyncpg
        # knows neither parameter as an argument, so without this no connection opens.
        @sa.event.listens_for(engine.sync_engine, "do_connect")
        def check_server(_dialect: Any, _entry: Any, _args: Any, params: dict[str, Any]) -> None:
            params.pop("sslmode", None)
            params.pop("sslrootcert", None)
            params["ssl"] = proof

    return engine


def create_sql_engine(
    url: str, *, session_settings: Mapping[str, str] | None = None,
    pool_size: int | None = None, pool_timeout: float | None = None,
    keep_connections: bool = True, autocommit: bool = False,
) -> AsyncEngine:
    """Create the read/write engine. A `pool_size` caps its connections with no overflow; a
    checkout waits `pool_timeout` at most. Without `keep_connections` each is closed after use,
    or at the end of the `one_piece_of_work` it is used in, under the same cap."""
    options: dict[str, Any] = {} if pool_size is None else {"pool_size": pool_size,
                                                            "max_overflow": 0}
    if pool_timeout is not None:
        options["pool_timeout"] = pool_timeout
    if autocommit:
        options["isolation_level"] = "AUTOCOMMIT"
    engine = _async_engine(url, session_settings or {}, **options)
    if not keep_connections:
        _PIECES[engine.sync_engine] = pieces = _Pieces()
        sa.event.listen(engine.sync_engine, "checkout", pieces._taken)
        sa.event.listen(engine.sync_engine, "reset", pieces._returned)
    return engine


@asynccontextmanager
async def one_piece_of_work(engine: AsyncEngine) -> AsyncIterator[None]:
    """Keep the connections of an engine made without `keep_connections` until the last piece of
    work under way ends, and close them then: the process may be frozen after it. Without this a
    turn opens about 150, one after another. Any other engine keeps its own as always."""
    pieces = _PIECES.get(engine.sync_engine)
    if pieces is None:
        yield
        return
    pieces.running += 1
    try:
        yield
    finally:
        pieces.running -= 1
        if not pieces.running:
            await pieces._close_idle()


def reading(engine: AsyncEngine) -> AsyncEngine:
    """`engine`'s own connections, for reads whose statements each stand alone: nothing is begun or
    ended around them, which saves two of three trips. Never for a write or a snapshot."""
    return engine.execution_options(isolation_level="AUTOCOMMIT", clock_of=engine.sync_engine)


def create_readonly_sql_engine(url: str) -> AsyncEngine:
    """Enforce read-only operation in PostgreSQL so operator queries cannot accidentally mutate
    live data.
    """
    return _async_engine(url, {"default_transaction_read_only": "on"})


def sync_url_for(url: str, *, session_settings: Mapping[str, str] | None = None) -> str:
    """Derive the psycopg URL from the application URL so synchronous migrations and
    asynchronous callers use the same database.
    """
    address = database_address(url)
    if session_settings:
        options = " ".join(f"-c {key}={value}" for key, value in session_settings.items())
        address = address.update_query_dict({"options": options})
    return address.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)


def create_sync_engine(
    url: str, *, session_settings: Mapping[str, str] | None = None, autocommit: bool = False,
    poolclass: type[sa.Pool] | None = None,
) -> sa.Engine:
    """Create the synchronous engine that migrations and their checks use. It takes no other
    option, because `connect_args` could turn the server's check off."""
    return sa.create_engine(
        sync_url_for(url, session_settings=session_settings), poolclass=poolclass,
        hide_parameters=True, isolation_level="AUTOCOMMIT" if autocommit else None)


def listen_dsn(url: str) -> str:
    """The plain `postgresql://` address asyncpg takes, from the engine's SQLAlchemy URL."""
    return database_address(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def connect_listener(dsn: str, name: str) -> Any:
    """Open one connection outside every pool, known to the server as `name`."""
    return await asyncpg.connect(dsn, server_settings={"application_name": name})


def bind_sql_clock(engine: AsyncEngine, clock: Callable[[], datetime]) -> None:
    """Set the subject's clock on its own transactions, including pooled connections."""
    engine.update_execution_options(semantic_clock=clock)

    @sa.event.listens_for(engine.sync_engine, "begin")
    def set_clock(conn: sa.Connection) -> None:
        conn.exec_driver_sql("SELECT set_config('nora.subject_clock', $1, true)",
                             (clock().isoformat(),))


def sql_clock(conn: AsyncConnection, fallback: Any) -> Any:
    """Use the composed clock for a write, preserving the production default."""
    sync_conn = conn.sync_connection
    if sync_conn is None:
        return fallback
    options = sync_conn.get_execution_options()
    # A `reading` engine keeps a copy of its options, and a clock may be bound after it was made.
    if (source := options.get("clock_of")) is not None:
        options = source.get_execution_options()
    clock = options.get("semantic_clock")
    return clock() if clock is not None else fallback
