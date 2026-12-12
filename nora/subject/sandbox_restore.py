"""Restore historical cuts into private, revocation-guarded sandboxes."""

import asyncio
import contextlib
import sys
from collections.abc import AsyncGenerator
from datetime import datetime

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from nora.infra.sql import create_readonly_sql_engine, snapshot_at
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import (
    RestoreRevocations as RestoreRevocations,
)
from nora.infra.sql.graph_revocations import (
    RevocationsUnavailableError,
    capture_restore_revocations,
    install_revocations_in,
    restore_mark_in,
)
from nora.infra.sql.migrations_runner import (
    SourceRevisionMismatchError,
    current_revision,
    head_revision,
    prepare_graph_query_schema,
    revision_is_known,
    run_migrations,
)
from nora.infra.sql.snapshot_at import SeedReport
from nora.subject.eval_evidence import EvidenceError, current

REVOCATION_AUTHORITY_ENV = "NORA_EVAL_REVOCATION_AUTHORITY_URL"
_HARNESS_SETTINGS = (
    ("max_parallel_maintenance_workers", "0"),
    ("maintenance_work_mem", "256MB"),
    ("synchronous_commit", "off"),
)


def harness_engine(url: str) -> AsyncEngine:
    return create_sql_engine(url, session_settings=dict(_HARNESS_SETTINGS))


def _migrate_harness_database(url: str, *, prepare: bool) -> None:
    settings = dict(_HARNESS_SETTINGS)
    if prepare:
        prepare_graph_query_schema(url, reader_indexes=True, session_settings=settings)
    run_migrations(url, session_settings=settings)


async def _migrate_in_worker(url: str, *, prepare: bool = False) -> None:
    # Alembic is synchronous. A process can be stopped before the sandbox is dropped.
    worker = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        "import sys; from nora.subject.sandbox_restore import _migrate_harness_database; "
        "_migrate_harness_database(sys.stdin.buffer.read().decode(), "
        "prepare=sys.argv[1] == 'prepare')",
        "prepare" if prepare else "migrate",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await worker.communicate(url.encode())
    finally:
        if worker.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                worker.kill()
            await worker.wait()
    if worker.returncode != 0:
        raise EvidenceError(f"harness database migration failed (exit {worker.returncode})")


def require_revocation_authority(url: str | None) -> str:
    if not url or not url.strip():
        raise EvidenceError(f"no revocation authority is configured ({REVOCATION_AUTHORITY_ENV})")
    try:
        address = make_url(url)
    except (ArgumentError, ValueError):
        raise EvidenceError(f"invalid revocation authority ({REVOCATION_AUTHORITY_ENV})") from None
    if (address.drivername != "postgresql+asyncpg" or not address.host or not address.database
            or {"host", "port", "database", "dsn"} & address.query.keys()
            or (address.port is not None and not 0 < address.port < 65536)):
        raise EvidenceError(f"invalid revocation authority ({REVOCATION_AUTHORITY_ENV})")
    if address.port is None:
        return address.set(port=5432).render_as_string(hide_password=False)
    return url


async def acquire_replay_revocations(
    revocation_authority_url: str | None,
) -> RestoreRevocations:
    """Acquire the source proof for a replay without giving evals an infra dependency."""
    authority = require_revocation_authority(revocation_authority_url)
    try:
        overlay = await capture_restore_revocations(authority)
    except RevocationsUnavailableError as exc:
        raise EvidenceError(str(exc)) from None
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="replay_stimulus",
                        **overlay.mark.as_revocation_receipt())
    return overlay


async def require_renumberable_cut(authority: str, unit: str) -> RestoreRevocations:
    overlay = await capture_restore_revocations(authority)
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="renumbered_snapshot",
                        **overlay.mark.as_revocation_receipt())
    if any(scope in {"", unit} for scope, _, _ in overlay.keys):
        raise ValueError("renumbered snapshot cannot apply current revocations; use a full restore")
    return overlay


async def _fresh_overlay(authority: str, previous: RestoreRevocations) -> RestoreRevocations:
    overlay = await capture_restore_revocations(authority, previous)
    if overlay != previous:
        raise RevocationsUnavailableError("source revocations changed while acquiring the restore")
    return overlay


async def bind_renumbered_cut(
    authority: str, database_url: str, previous: RestoreRevocations,
) -> None:
    overlay = await _fresh_overlay(authority, previous)
    target = create_sql_engine(database_url)
    try:
        async with target.begin() as conn:
            await install_revocations_in(conn, overlay)
    finally:
        await target.dispose()


async def verify_restored_cut(
    revocation_authority_url: str | None, database_url: str, *, acquisition: str,
    previous: RestoreRevocations | None = None,
) -> None:
    """Refuse a copied artifact when its installed source proof is no longer current."""
    authority = require_revocation_authority(revocation_authority_url)
    target = create_readonly_sql_engine(database_url)
    try:
        async with target.connect() as conn:
            installed = await restore_mark_in(conn)
    finally:
        await target.dispose()
    overlay = await capture_restore_revocations(authority, previous)
    if overlay.digest != installed:
        raise RevocationsUnavailableError("source revocations changed while acquiring the restore")
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition=acquisition,
                        **overlay.mark.as_revocation_receipt())


@contextlib.asynccontextmanager
async def _same_schema_copy(
    source_url: str, *, name: str | None = None, migration_head: str | None = None,
) -> AsyncGenerator[str]:
    revision = await asyncio.to_thread(current_revision, source_url)
    if revision == (migration_head if migration_head is not None else head_revision()):
        yield source_url
        return
    if revision is None or not revision_is_known(revision):
        raise SourceRevisionMismatchError("the snapshot source revision is unavailable")
    from nora.subject.sandbox import sandbox_database

    async with sandbox_database(
        source_url, template=make_url(source_url).database, name=name, disconnect_template=False,
    ) as private:
        if name is None:
            await asyncio.to_thread(prepare_graph_query_schema, private, reader_indexes=True)
            await asyncio.to_thread(run_migrations, private)
        else:
            await _migrate_in_worker(private, prepare=True)
        yield private


@contextlib.asynccontextmanager
async def sandbox_as_of(
    source_url: str, at: datetime, *, template: str | None = None, name: str | None = None,
    revocations: RestoreRevocations | None = None, revocation_authority_url: str | None = None,
    migrated_source: str | None = None,
) -> AsyncGenerator[tuple[str, SeedReport]]:
    """A fresh sandbox (`sandbox_database`) holding EVERY restorable store as
    it stood at `at` in the source — `nora snapshot --at T`'s seeding, into
    the per-case database the harness clones from the blank template.

    Unlike `sandbox_from_snapshot`, which reconstructs one room's four tiers
    and rewrites them through the stores, this copies every row with its own
    ids, sender ids included, so a subject composed against the result reads
    what Nora read then. Seeded BEFORE any subject is composed against it, so
    the target is empty (`snapshot_at.seed` refuses one that is not).
    Memory, the Rollup before migration 0071 and events before 0074 are not
    restored; `snapshot_at.EXCEPTED` says why. Yields the sandbox's URL and what was copied.
    """
    from nora.subject.sandbox import sandbox_database

    authority = require_revocation_authority(revocation_authority_url)
    overlay = revocations
    if overlay is None:
        overlay = await capture_restore_revocations(authority)
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="sandbox_open",
                        **overlay.mark.as_revocation_receipt())
    migrate_blank = _migrate_in_worker if migrated_source is not None else None
    async with sandbox_database(
        source_url, template=template, name=name, migrate_blank=migrate_blank,
    ) as url:
        copy_context = (_same_schema_copy(source_url) if migrated_source is None
                        else contextlib.nullcontext(migrated_source))
        async with copy_context as copy:
            source = create_readonly_sql_engine(copy)
            target = create_async_engine(url) if migrated_source is None else harness_engine(url)
            try:
                report = await snapshot_at.seed(source, target, at, revocations=overlay)
            finally:
                await source.dispose()
                await target.dispose()
        await verify_restored_cut(authority, url, acquisition="sandbox_copy", previous=overlay)
        yield url, report
