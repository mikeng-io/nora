"""Run Alembic synchronously from the application database URL without relying on a mounted ini
file. Serialize startup upgrades and stamping with a session lock because multiple containers
can race the same DDL across transaction boundaries.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from nora.domain.graph_stimuli import EmissionPolicy
from nora.infra.sql.engine import (
    DatabaseRefusedError,
    create_sql_engine,
    create_sync_engine,
    sync_url_for,
)
from nora.infra.sql.migrations import to_instance

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection
    from sqlalchemy.ext.asyncio import AsyncEngine

_Repair = TypeVar("_Repair")

log = logging.getLogger("nora.infra.sql.migrations_runner")

_MIGRATIONS = Path(__file__).resolve().parent / "migrations"
_GRAPH_CUTOVER = "0165_cognitive_graph_cutover"
_ONLINE_DDL_RETRY_SECONDS = 120.0
_ONLINE_DDL_ATTEMPTS = 120
_ONLINE_DDL_PAUSE_SECONDS = 0.25
_ONLINE_PREPARATION_BATCH_ROWS = 128
#: PostgreSQL cancels an autovacuum blocking DDL, ANALYZE or an index build only after the waiter
#: has waited deadlock_timeout (1s by default), longer than the 750ms lock waits used here.
_UPGRADE_DEADLOCK_TIMEOUT = "100ms"

#: Keep this key stable across processes because changing it mid-upgrade allows concurrent
#: migrations.
MIGRATION_LOCK_KEY = 0x4E4F52414D494752

#: Poll because CREATE INDEX CONCURRENTLY waits for other statements to finish, including a
#: blocking advisory lock request that would itself wait for the migration.
MIGRATION_LOCK_POLL_INTERVAL_S = 0.1

#: Bound acquisition time because a stalled holder would otherwise block every starting process
#: silently.
MIGRATION_LOCK_DEADLINE_S = 600.0

#: How often `_migration_lock` logs while still waiting past the first
#: attempt, so a genuinely long wait shows up in `docker compose logs` rather
#: than only at the deadline.
MIGRATION_LOCK_LOG_INTERVAL_S = 30.0


def alembic_config(
    url: str, *, serial_index_maintenance: bool = False, workspaces: Collection[str] | None = None,
) -> Config:
    """`workspaces`: those policy.toml names; None is unread, and `0225_instance` moves nothing."""
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", sync_url_for(url).replace("%", "%%"))
    if serial_index_maintenance:
        cfg.attributes["serial_index_maintenance"] = True
    if workspaces is not None:
        cfg.attributes["workspaces"] = frozenset(workspaces)
    return cfg


def head_revision() -> str:
    return ScriptDirectory(str(_MIGRATIONS)).get_current_head() or ""


def current_revision(url: str) -> str | None:
    engine = create_sync_engine(url)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def current_heads(url: str) -> tuple[str, ...]:
    """Read all committed migration tips."""
    engine = create_sync_engine(url)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_heads()
    finally:
        engine.dispose()


def revision_is_known(revision: str) -> bool:
    """Check revision membership against local scripts without touching the source database.
    The chain is linear, so a known revision is an ancestor of head or head itself."""
    script = ScriptDirectory(str(_MIGRATIONS))
    try:
        return script.get_revision(revision) is not None
    except CommandError:
        return False


class SourceRevisionMismatchError(RuntimeError):
    """Refuse evaluation when source migration ancestry cannot be established from this checkout."""


@contextlib.contextmanager
def _migration_lock(url: str) -> Iterator[None]:
    """Hold the lock on a dedicated connection to leave caller transactions untouched."""
    engine = create_sync_engine(url)
    try:
        with engine.connect() as conn:
            start = time.monotonic()
            waiting_logged = False
            last_logged = start
            while not conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": MIGRATION_LOCK_KEY}
            ).scalar():
                conn.commit()
                now = time.monotonic()
                elapsed = now - start
                if not waiting_logged:
                    log.warning(
                        "run_migrations: MIGRATION_LOCK_KEY held by another "
                        "process — waiting (deadline %.0fs)",
                        MIGRATION_LOCK_DEADLINE_S,
                    )
                    waiting_logged = True
                    last_logged = now
                elif now - last_logged >= MIGRATION_LOCK_LOG_INTERVAL_S:
                    log.warning(
                        "run_migrations: still waiting for MIGRATION_LOCK_KEY "
                        "(%.0fs elapsed)",
                        elapsed,
                    )
                    last_logged = now
                if elapsed >= MIGRATION_LOCK_DEADLINE_S:
                    raise RuntimeError(
                        f"timed out after {MIGRATION_LOCK_DEADLINE_S:.0f}s waiting "
                        f"for MIGRATION_LOCK_KEY — another process's migration "
                        f"appears to be stuck, not merely slow"
                    )
                time.sleep(MIGRATION_LOCK_POLL_INTERVAL_S)
            conn.commit()
            try:
                yield
            finally:
                # Guarded: an unlock that raises must never replace the wrapped call's exception.
                try:
                    conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK_KEY}
                    )
                    conn.commit()
                except Exception:
                    log.warning(
                        "run_migrations: failed to release MIGRATION_LOCK_KEY "
                        "explicitly — closing the connection below still "
                        "releases it",
                        exc_info=True,
                    )
    finally:
        engine.dispose()


def _outwaiting_autovacuum(
    url: str, session_settings: Mapping[str, str] | None,
) -> Mapping[str, str] | None:
    """Add the upgrade's deadlock_timeout when this role may set it; otherwise keep the server's."""
    if session_settings and "deadlock_timeout" in session_settings:
        return session_settings
    engine = create_sync_engine(url, session_settings=session_settings)
    try:
        with engine.connect() as conn:
            allowed = conn.scalar(text("SELECT has_parameter_privilege('deadlock_timeout', 'SET')"))
    finally:
        engine.dispose()
    if not allowed:
        log.warning("upgrade sessions keep the server's deadlock_timeout: this role may not set it")
        return session_settings
    return {**(session_settings or {}), "deadlock_timeout": _UPGRADE_DEADLOCK_TIMEOUT}


def run_migrations(
    url: str, *, session_settings: Mapping[str, str] | None = None,
    workspaces: Collection[str] | None = None,
) -> None:
    """Serialize upgrades so a waiting process checks the head after the winner commits and can
    safely do nothing. Whoever passes `workspaces` finishes what one that could not left waiting.
    """
    session_settings = _outwaiting_autovacuum(url, session_settings)
    sync_url = sync_url_for(url, session_settings=session_settings)
    with _migration_lock(sync_url):
        command.upgrade(alembic_config(sync_url, workspaces=workspaces), "head")
        if workspaces is not None:
            with _sync_transaction(sync_url) as conn:
                if to_instance.waits(conn):
                    to_instance.settle(conn, workspaces)


@contextlib.contextmanager
def _sync_transaction(url: str) -> Iterator[Connection]:
    engine = create_sync_engine(url)
    try:
        with engine.begin() as conn:
            yield conn
    finally:
        engine.dispose()


def waits_for_policy(url: str) -> bool:
    """Whether what stands on a workspace still waits for a migration that read policy.toml."""
    with _sync_transaction(sync_url_for(url)) as conn:
        return to_instance.waits(conn)


def refuse_schema_behind(found: Sequence[str]) -> None:
    """Refuse a schema whose tips are behind this build. One it does not know passes as newer,
    because a deploy migrates first and the processes it has not replaced yet still serve."""
    head = head_revision()
    if tuple(found) == (head,):
        return
    at = ", ".join(found) or "no revision"
    if not found or any(tip != head and revision_is_known(tip) for tip in found):
        raise DatabaseRefusedError(f"the database schema is at {at} and this build needs {head}: "
                                   "run `nora migrate`, then start again")
    log.warning("the database schema is at %s, which this build does not know; taking it as a "
                "newer one", at)


def check_schema(url: str) -> None:
    """Refuse a schema behind this build, only reading it."""
    refuse_schema_behind(current_heads(url))


def start_database(
    url: str, *, migrate_at_start: bool, keep_connections: bool,
    workspaces: Collection[str] | None = None,
) -> AsyncEngine:
    """Bring the schema to head, or only check it, then open a starting process's engine. Nora
    alone passes `workspaces`; the others need not wait for the move she makes with them."""
    if migrate_at_start:
        run_migrations(url, workspaces=workspaces)
    else:
        check_schema(url)
        if workspaces is not None and waits_for_policy(url):
            raise DatabaseRefusedError("what stands on a workspace has not moved to the instance: "
                                       "run `nora migrate`, then start again")
    return create_sql_engine(url, keep_connections=keep_connections)


def database_use_from_env(env: Mapping[str, str]) -> dict[str, bool]:
    """The two settings of `start_database` for a bridge that reads no config.toml: `true` or
    `false`; unset or empty is `true`, and any other word is refused."""
    use = {}
    for setting in ("migrate_at_start", "keep_connections"):
        name = f"NORA_STORE_{setting.upper()}"
        value = env.get(name) or "true"
        if value not in ("true", "false"):
            raise SystemExit(f"{name} must be true or false")
        use[setting] = value == "true"
    return use


class OnlinePreparationBusyError(Exception):
    """An online preparation try-lock found a concurrent writer."""


@dataclass
class OnlinePreparationBatch:
    step: str
    size: int = field(default_factory=lambda: _ONLINE_PREPARATION_BATCH_ROWS)

    def __post_init__(self) -> None:
        log.info("Online graph preparation: %s starting batch size %d", self.step, self.size,
                 extra={"online_batch_step": self.step, "online_batch_size": self.size})

    def _halve(self, exc: DBAPIError) -> None:
        if self.size == 1:
            raise RuntimeError(
                f"Online graph preparation stopped at {self.step}: "
                "work exceeded the 750 ms limit for a single row. "
                "Preparation can resume from the last committed work."
            ) from exc
        self.size //= 2
        log.warning("Online graph preparation: %s work exceeded 750 ms; batch size is now %d",
                    self.step, self.size,
                    extra={"online_batch_step": self.step, "online_batch_size": self.size})


def _online_statement_timeout(exc: DBAPIError) -> bool:
    cause = getattr(exc.orig, "__cause__", None)
    return (
        getattr(exc.orig, "sqlstate", None) == "57014"
        and getattr(cause, "message", "") == "canceling statement due to statement timeout"
    )


def _online_lock_timeout(exc: DBAPIError) -> bool:
    sqlstate = getattr(exc.orig, "sqlstate", None)
    if sqlstate == "55P03":
        return True
    if not _online_statement_timeout(exc):
        return False
    # asyncpg is the cause of SQLAlchemy's adapter error. PostgreSQL adds
    # tuple context while waiting for a concurrent write to a row or index key.
    cause = getattr(exc.orig, "__cause__", None)
    context = getattr(cause, "context", "") or ""
    return any(
        line.startswith(("while locking tuple ", "while updating tuple ", "while deleting tuple ",
                         "while inserting index tuple ",
                         'SQL function "nora_graph_visibility_lock" statement 1'))
        for line in context.splitlines()
    )


def _online_lock_failure(exc: Exception, step: str, attempt: int, deadline: float) -> None:
    if attempt == _ONLINE_DDL_ATTEMPTS or time.monotonic() >= deadline:
        raise RuntimeError(
            f"Online graph preparation stopped at {step}: lock timeout after {attempt} attempts. "
            "Run preparation again after the conflicting transaction finishes."
        ) from exc
    log.warning(
        "Online graph preparation: %s lock timeout on attempt %d/%d; retrying",
        step, attempt, _ONLINE_DDL_ATTEMPTS, extra={
            "online_ddl_step": step,
            "online_lock_sqlstate": getattr(getattr(exc, "orig", None), "sqlstate", None),
        },
    )


def _retry_online_ddl(step: str, action: Callable[[], None]) -> None:
    deadline = time.monotonic() + _ONLINE_DDL_RETRY_SECONDS
    for attempt in range(1, _ONLINE_DDL_ATTEMPTS + 1):
        try:
            action()
            return
        except DBAPIError as exc:
            if not _online_lock_timeout(exc):
                raise
            _online_lock_failure(exc, step, attempt, deadline)
            time.sleep(_ONLINE_DDL_PAUSE_SECONDS)


async def online_preparation_attempts(
    work: str | OnlinePreparationBatch,
) -> AsyncIterator[contextlib.AbstractAsyncContextManager[None]]:
    """Retry work after its transaction releases locks and rolls back."""
    import asyncio

    if isinstance(work, OnlinePreparationBatch):
        batch, step = work, work.step
    else:
        batch, step = None, work
    deadline = time.monotonic() + _ONLINE_DDL_RETRY_SECONDS
    attempt = 1
    while True:
        pause: float | None = None

        @contextlib.asynccontextmanager
        async def attempt_scope(number: int) -> AsyncIterator[None]:
            nonlocal pause
            try:
                yield
            except (OnlinePreparationBusyError, DBAPIError) as exc:
                if isinstance(exc, DBAPIError) and not _online_lock_timeout(exc):
                    if batch is None or not _online_statement_timeout(exc):
                        raise
                    batch._halve(exc)
                    pause = 0.0
                    return
                _online_lock_failure(exc, step, number, deadline)
                pause = _ONLINE_DDL_PAUSE_SECONDS

        yield attempt_scope(attempt)
        if pause is None:
            return
        if pause:
            attempt += 1
            await asyncio.sleep(pause)


def _advance_online(url: str, config: Config, target: str) -> None:
    history = [r.revision for r in ScriptDirectory.from_config(config).iterate_revisions(
        "heads", "base",
    )]

    def advance() -> None:
        # Alembic rolls back transactional DDL on failure. Start the next
        # attempt from the last committed revision, after releasing the lock.
        with _migration_lock(url):
            current = current_revision(url)
            if current is None or history.index(current) > history.index(target):
                command.upgrade(config, target)

    _retry_online_ddl(f"upgrade to {target}", advance)


def prepare_graph_query_schema(
    url: str, *, reader_indexes: bool = False,
    session_settings: Mapping[str, str] | None = None,
    emission: EmissionPolicy = EmissionPolicy(),  # noqa: B008 -- frozen
) -> tuple[float, float, float, float, int]:
    """Install graph storage and repair derived state. Return phase seconds and updated rows."""
    import asyncio

    from nora.infra.sql.aggregate_revocations import backfill_aggregate_revocations
    from nora.infra.sql.graph_replay_prepare import backfill_receipt_inputs, bootstrap_ready
    from nora.infra.sql.media_revocation_prepare import backfill_media_revocations
    from nora.infra.sql.migrations.search_room_key import ROOM_KEY_MISSING, backfill_room_key
    from nora.infra.sql.registry_routes import backfill_routes, backfill_search_planes
    from nora.infra.sql.search_short_vector_prepare import backfill_search_short_vector

    session_settings = _outwaiting_autovacuum(url, session_settings)

    async def repair(backfill: Callable[[AsyncEngine], Awaitable[_Repair]]) -> _Repair:
        engine = create_sql_engine(url, session_settings=session_settings)
        try:
            return await backfill(engine)
        finally:
            await engine.dispose()

    async def check_room_fill(engine: AsyncEngine) -> None:
        async with engine.connect() as conn:
            if await conn.scalar(ROOM_KEY_MISSING):
                raise RuntimeError("the search-plane refill left room keys unset")

    sync_url = sync_url_for(url, session_settings=session_settings)
    config = alembic_config(sync_url, serial_index_maintenance=True)
    # The cutover installs all graph tables and indexes atomically. The same
    # command also repairs derived state on already migrated eval copies.
    config.attributes["prepare_search_room_key"] = True
    started = time.monotonic()
    _advance_online(sync_url, config, _GRAPH_CUTOVER)
    expanded = time.monotonic()
    changed = asyncio.run(repair(backfill_routes))
    asyncio.run(repair(backfill_search_planes))
    asyncio.run(repair(backfill_receipt_inputs))
    asyncio.run(repair(lambda engine: bootstrap_ready(engine, emission)))
    if reader_indexes:
        prepare_claim_revocations(url, session_settings=session_settings)
        asyncio.run(repair(backfill_aggregate_revocations))
        asyncio.run(repair(backfill_search_short_vector))
        asyncio.run(repair(backfill_room_key))
    asyncio.run(repair(check_room_fill))
    backfilled = time.monotonic()
    if reader_indexes:
        _retry_online_ddl("replace search room indexes",
                          lambda: _replace_search_room_indexes(sync_url))
    analyze_started = time.monotonic()
    asyncio.run(repair(lambda engine: _analyze_graph_query_tables(
        engine, reader_indexes, analyze_search=not reader_indexes,
    )))
    if reader_indexes:
        _retry_online_ddl("vacuum graph_search", lambda: _vacuum_search_room_key(sync_url))
    analyze_seconds = time.monotonic() - analyze_started
    media_seconds = 0.0
    if reader_indexes:
        media_start = time.monotonic()
        asyncio.run(repair(backfill_media_revocations))
        media_seconds = time.monotonic() - media_start
    return (
        expanded - started, backfilled - expanded + media_seconds,
        analyze_started - backfilled, analyze_seconds, changed,
    )


def _replace_search_room_indexes(url: str) -> None:
    from nora.infra.sql.migrations.search_room_key import replace_room_indexes

    engine = create_sync_engine(url, autocommit=True)
    try:
        with _migration_lock(url), engine.connect() as conn:
            replace_room_indexes(conn, lexical_time=True, vector_time=True)
    finally:
        engine.dispose()


def _vacuum_search_room_key(url: str) -> None:
    engine = create_sync_engine(url, autocommit=True)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SET lock_timeout = '750ms'")
            # TRUNCATE FALSE avoids an exclusive lock on the end of the heap.
            conn.exec_driver_sql("VACUUM (ANALYZE, TRUNCATE FALSE) graph_search")
    finally:
        engine.dispose()


async def _analyze_graph_query_tables(
    engine: AsyncEngine, reader_indexes: bool, *, analyze_search: bool = True,
) -> None:
    from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES

    tables = (
        *ITEM_SOURCES, *AGGREGATE_FAMILIES, "claim", "edge", "entity", "intention",
        "source_health", "registry", "row_history", "graph_restore_revocation",
        "graph_replay_receipt", "graph_replay_receipt_input",
        "graph_replay_ready_input", "graph_replay_ready_state",
    )
    if reader_indexes:
        tables += ("graph_claim_revocation", "graph_aggregate_revocation")
    if analyze_search:
        tables += ("graph_search",)
    quote = engine.dialect.identifier_preparer.quote
    async with engine.connect() as conn:
        for table in tables:
            async for attempt in online_preparation_attempts(f"analyze {table}"):
                async with attempt, conn.begin():
                    await conn.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
                    present = await conn.scalar(
                        text("SELECT to_regclass(:table) IS NOT NULL"), {"table": table},
                    )
                    if not present:
                        continue
                    await conn.exec_driver_sql(f"ANALYZE {quote(table)}")


def prepare_claim_revocations(
    url: str, *, session_settings: Mapping[str, str] | None = None,
) -> None:
    """Expand and backfill the claim guard after graph query storage is ready."""
    import asyncio

    from nora.infra.sql.claim_revocation_prepare import backfill_claim_revocations

    session_settings = _outwaiting_autovacuum(url, session_settings)
    sync_url = sync_url_for(url, session_settings=session_settings)
    config = alembic_config(sync_url, serial_index_maintenance=True)
    _advance_online(sync_url, config, _GRAPH_CUTOVER)

    async def repair() -> None:
        engine = create_sql_engine(url, session_settings=session_settings)
        try:
            await backfill_claim_revocations(engine)
        finally:
            await engine.dispose()

    asyncio.run(repair())


def stamp_head(url: str) -> None:
    """Mark an already-correct database as being at head without running any
    migration. Serialized the same way as `run_migrations`, against the same lock key —
    the two must never run against one database at the same time either."""
    with _migration_lock(url):
        command.stamp(alembic_config(url), "head")
