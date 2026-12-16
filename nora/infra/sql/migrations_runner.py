"""Run Alembic synchronously from the application database URL without relying on a mounted ini
file. Serialize startup upgrades and stamping with a session lock because multiple containers
can race the same DDL across transaction boundaries.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

_Repair = TypeVar("_Repair")

log = logging.getLogger("nora.infra.sql.migrations_runner")

_MIGRATIONS = Path(__file__).resolve().parent / "migrations"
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


def sync_url_for(url: str, *, session_settings: Mapping[str, str] | None = None) -> str:
    """Derive the psycopg URL from the application URL so synchronous migrations and
    asynchronous callers use the same database.
    """
    parsed = make_url(url)
    if session_settings:
        options = " ".join(f"-c {key}={value}" for key, value in session_settings.items())
        parsed = parsed.update_query_dict({"options": options})
    return parsed.set(drivername="postgresql+psycopg").render_as_string(
        hide_password=False
    )


def alembic_config(url: str, *, serial_index_maintenance: bool = False) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", sync_url_for(url).replace("%", "%%"))
    if serial_index_maintenance:
        cfg.attributes["serial_index_maintenance"] = True
    return cfg


def head_revision() -> str:
    return ScriptDirectory(str(_MIGRATIONS)).get_current_head() or ""


def current_revision(url: str) -> str | None:
    engine = create_engine(sync_url_for(url))
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def current_heads(url: str) -> tuple[str, ...]:
    """Read committed migration tips, including intermediate fork states."""
    engine = create_engine(sync_url_for(url))
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_heads()
    finally:
        engine.dispose()


def _preparation_revision(url: str) -> str | None:
    """Read the graph arm while its independent registry arm is still unjoined."""
    heads = current_heads(url)
    if "0164_resource_registry" in heads:
        heads = tuple(head for head in heads if head != "0164_resource_registry")
        if not heads:
            return "0163_managed_history"
    if len(heads) > 1:
        raise CommandError("Ambiguous graph migration preparation heads")
    return heads[0] if heads else None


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
    engine = create_engine(sync_url_for(url))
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
    engine = create_engine(sync_url_for(url, session_settings=session_settings))
    try:
        with engine.connect() as conn:
            allowed = conn.scalar(text("SELECT has_parameter_privilege('deadlock_timeout', 'SET')"))
    finally:
        engine.dispose()
    if not allowed:
        log.warning("upgrade sessions keep the server's deadlock_timeout: this role may not set it")
        return session_settings
    return {**(session_settings or {}), "deadlock_timeout": _UPGRADE_DEADLOCK_TIMEOUT}


def run_migrations(url: str, *, session_settings: Mapping[str, str] | None = None) -> None:
    """Serialize upgrades so a waiting process checks the head after the winner commits and can
    safely do nothing.
    """
    session_settings = _outwaiting_autovacuum(url, session_settings)
    sync_url = sync_url_for(url, session_settings=session_settings)
    with _migration_lock(sync_url):
        command.upgrade(alembic_config(sync_url), "head")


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
            current = _preparation_revision(url)
            if current is None or history.index(current) > history.index(target):
                command.upgrade(config, target)

    _retry_online_ddl(f"upgrade to {target}", advance)


def prepare_graph_query_schema(
    url: str, *, reader_indexes: bool = False,
    session_settings: Mapping[str, str] | None = None,
) -> tuple[float, float, float, float, int]:
    """Run online expansion before startup. Return phase seconds and updated rows."""
    import asyncio

    from nora.infra.sql.aggregate_revocations import backfill_aggregate_revocations
    from nora.infra.sql.engine import create_sql_engine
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

    def advance(target: str) -> None:
        _advance_online(sync_url, config, target)

    async def check_room_fill(engine: AsyncEngine) -> None:
        async with engine.connect() as conn:
            if await conn.scalar(ROOM_KEY_MISSING):
                raise RuntimeError("the search-plane refill left room keys unset")

    sync_url = sync_url_for(url, session_settings=session_settings)
    config = alembic_config(sync_url, serial_index_maintenance=True)
    directory = ScriptDirectory.from_config(config)
    started = time.monotonic()
    # Either phase that fills the search planes projects their room key in the same fill.
    from_before_search_planes = _before_search_planes(sync_url, directory)
    config.attributes["prepare_search_room_key"] = from_before_search_planes
    advance("0185_registry_route")
    expanded = time.monotonic()
    advance("0186_query_access")
    advance("0187_query_validate")
    access_indexed = time.monotonic()
    changed = asyncio.run(repair(backfill_routes))
    backfilled = time.monotonic()
    advance("0189_search_scope_index")
    scope_indexed = time.monotonic()
    asyncio.run(repair(backfill_search_planes))
    if from_before_search_planes:
        asyncio.run(repair(check_room_fill))
    search_backfilled = time.monotonic()
    advance("0191_replay_membership")
    replay_expanded = time.monotonic()
    asyncio.run(repair(backfill_receipt_inputs))
    asyncio.run(repair(bootstrap_ready))
    replay_ready = time.monotonic()
    reader_seconds = 0.0
    revocation_seconds = 0.0
    if reader_indexes:
        prepare_claim_revocations(url, session_settings=session_settings)
        started_indexes = time.monotonic()
        revocation_seconds = started_indexes - replay_ready
        advance("0195_due_guess_window")
        reader_seconds = time.monotonic() - started_indexes
        aggregate_start = time.monotonic()
        advance("0197_aggregate_revocations")
        asyncio.run(repair(backfill_aggregate_revocations))
        revocation_seconds += time.monotonic() - aggregate_start
        lineage_start = time.monotonic()
        advance("0199_search_lineage_room")
        reader_seconds += time.monotonic() - lineage_start
        short_vector_start = time.monotonic()
        advance("0201_search_short_vector")
        asyncio.run(repair(backfill_search_short_vector))
        revocation_seconds += time.monotonic() - short_vector_start
        lexical_start = time.monotonic()
        advance("0203_search_lexical_room")
        reader_seconds += time.monotonic() - lexical_start
        room_started = time.monotonic()
        advance("0205_search_room_key")
        if not from_before_search_planes:
            asyncio.run(repair(backfill_room_key))
        revocation_seconds += time.monotonic() - room_started
        room_indexes_started = time.monotonic()
        _retry_online_ddl("replace search room indexes",
                          lambda: _replace_search_room_indexes(sync_url))
        reader_seconds += time.monotonic() - room_indexes_started
    analyze_started = time.monotonic()
    asyncio.run(repair(lambda engine: _analyze_graph_query_tables(
        engine, reader_indexes, analyze_search=not reader_indexes,
    )))
    if reader_indexes:
        _retry_online_ddl("vacuum graph_search", lambda: _vacuum_search_room_key(sync_url))
    analyze_seconds = time.monotonic() - analyze_started
    if reader_indexes:
        media_start = time.monotonic()
        advance("0209_media_revocation_keys")
        asyncio.run(repair(backfill_media_revocations))
        revocation_seconds += time.monotonic() - media_start
    return (
        expanded - started + replay_expanded - search_backfilled,
        (backfilled - access_indexed + search_backfilled - scope_indexed
         + replay_ready - replay_expanded + revocation_seconds),
        access_indexed - expanded + scope_indexed - backfilled + reader_seconds,
        analyze_seconds, changed,
    )


def _before_search_planes(url: str, directory: ScriptDirectory) -> bool:
    current = _preparation_revision(url)
    ordered = [revision.revision for revision in directory.iterate_revisions("heads", "base")]
    return current is None or ordered.index(current) > ordered.index("0188_graph_search_scope")


def _replace_search_room_indexes(url: str) -> None:
    from nora.infra.sql.migrations.search_room_key import replace_room_indexes

    engine = create_engine(sync_url_for(url), isolation_level="AUTOCOMMIT")
    try:
        with _migration_lock(url), engine.connect() as conn:
            replace_room_indexes(conn, lexical_time=True, vector_time=True)
    finally:
        engine.dispose()


def _vacuum_search_room_key(url: str) -> None:
    engine = create_engine(sync_url_for(url), isolation_level="AUTOCOMMIT")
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
        "registry", "row_history", "graph_restore_revocation",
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
    from nora.infra.sql.engine import create_sql_engine

    session_settings = _outwaiting_autovacuum(url, session_settings)
    sync_url = sync_url_for(url, session_settings=session_settings)
    config = alembic_config(sync_url, serial_index_maintenance=True)
    _advance_online(sync_url, config, "0193_claim_revocations")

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
