"""Nora as of T: every store's as-of-T view, copied into a sandbox database.

`nora snapshot --at T`.
Where `nora.infra.sql.snapshot` reconstructs ONE room's four tiers and has
the eval layer rewrite them through the stores, this copies what EVERY
restorable store held at T, row for row with its own ids, into a migrated
database that holds nothing yet — the per-case sandbox
`nora.subject.sandbox.sandbox_database` clones from the blank template. A
subject composed against it with its clock at T reads what Nora read then.

WHAT IS COPIED, per `nora.infra.sql.history`:

- every `HISTORY_TABLES` table: the version of each row open at T in
  `row_history` (a row hidden by then is not in it);
- every `APPEND_ONLY` table: the rows recorded at or before T;
- `row_history` itself up to T, with any supersession after T cleared, so the
  sandbox's own history as of any T' <= T answers as the source's does.

WHAT IS NOT, and the snapshot says so rather than leaving it empty
silently (`EXCEPTED`, printed by the CLI):

- **the Rollup before migration 0071**: from 0071 it is versioned
  builds with history, restored like every history table — the build
  `rollup_build` says was current at T, with its rows as they were at T —
  but its history starts at that migration, so a T before it holds none.
  (A Rollup AT an arbitrary watermark T can also be rebuilt from the Record
  restored here: it is a pure function of it.)
- **events and RSVPs before migration 0074**: updated in place
  until `event_revision` and RSVP transition rows started there, so a T
  before it holds none; restored like every other history/append-only table
  from 0074 on.
- **an event's `unit_id` before an operator's cross-room backfill**
  (see `0074_event_revision`'s module docstring): every event
  migrated by 0074 holds `unit_id = ''` until that backfill runs, so a
  restore at a T before it ran cannot resolve those rows to a unit either.

WHAT WAS IN FORCE: `in_force` reads the doctrine, the Dreamer's doctrine and
objectives, the three config files and the deploy recorded at or before T
(`nora.app.revisions` writes them at load), and `materialise` writes them out
as files a subject can be composed from. A corpus with no load recorded by T
is reported unavailable, never guessed from today's files.

SEEDING WRITES NO HISTORY OF ITS OWN. The trigger is switched off for the
seeding transaction (`SET LOCAL nora.row_history = 'off'`,
`history.CAPTURE_SETTING`): recording the copy as new writes would date
every restored row at the moment of the copy.

The source is only read (`plan`, `in_force` and the read half of `seed` take
a read-only transaction at REPEATABLE READ, so every table is read at one
instant of the source).

VERSIONS ARE DATED WHEN THE TRIGGER RAN, NOT WHEN THEIR TRANSACTION
COMMITTED. `recorded_at` is `clock_timestamp()` at the write, so a restore at
T includes a version whose transaction was still open at T and committed
after it (or later rolled back never reached the table at all). The window
is a transaction's length, milliseconds on every write path here; a T that
falls inside one is the only case where the restore differs from what a
reader at T could see.

THE SOURCE AND THE TARGET MUST BE AT THE SAME MIGRATION. `seed` refuses a
mismatch rather than copying rows into columns the source never had.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import REGCLASS
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.aggregate_writes import AggregateWrites, rollup_key
from nora.infra.sql.claim_revocation_prepare import rebuild_claim_revocations
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_replay_prepare import restore_receipt_inputs
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationsUnavailableError,
    install_revocations_in,
    install_rollup_revocations_in,
    read_revocations_in,
)
from nora.infra.sql.history import (
    APPEND_ONLY,
    CAPTURE_SETTING,
    DEFERRED,
    HISTORY_TABLES,
    append_only_as_of,
    as_of,
)
from nora.infra.sql.media_items import derive_media_items
from nora.infra.sql.registry_routes import RegistryRoutesUnavailableError, restore_routes
from nora.infra.sql.schema import (
    CONFIG_REVISION,
    DEPLOY_REVISION,
    DOCTRINE_REVISION,
    METADATA,
    REVISION_BLOB,
    ROW_HISTORY,
)

__all__ = [
    "BACKFILLED",
    "CONFIG_FILES",
    "EXCEPTED",
    "InForce",
    "InstructionLoad",
    "SeedReport",
    "SnapshotPlan",
    "SnapshotRefusedError",
    "copied_tables",
    "in_force",
    "materialise",
    "plan",
    "render_plan",
    "seed",
]

#: What a restore cannot hold, in the words the CLI prints.
EXCEPTED: tuple[str, ...] = (
    "the Rollup before migration 0071 (step 2): its history starts there, so a "
    "T before it holds no Rollup rows",
    "events and RSVPs before migration 0074 (step 2b): their history starts "
    "there, so a T before it holds none",
)

CONFIG_FILES: tuple[str, ...] = ("config.toml", "policy.toml", "identity.toml")


class SnapshotRefusedError(RuntimeError):
    """A snapshot that would answer wrongly rather than not at all: a source
    that keeps no history, a target that is the source or already holds
    rows."""


def copied_tables() -> tuple[str, ...]:
    """Every table a restore fills, in foreign-key order (parents first)."""
    wanted = set(HISTORY_TABLES) | set(APPEND_ONLY)
    return tuple(t.name for t in METADATA.sorted_tables if t.name in wanted)


@dataclass(frozen=True, slots=True)
class InstructionLoad:
    """One recorded load of an instruction corpus or a config file."""

    name: str
    loaded_at: datetime
    content_sha256: str
    #: path relative to the corpus directory -> content sha256. A config
    #: file is one entry named for itself.
    files: dict[str, str]
    assembled_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class InForce:
    """What was loaded at T. `None` is «no load recorded by T», which is
    unavailable, never «nothing was in force»."""

    doctrine: InstructionLoad | None
    dreamer: InstructionLoad | None
    config: dict[str, InstructionLoad | None]
    #: the newest `deploy_revision` row at or before T, as a mapping.
    deploy: dict[str, Any] | None

    def missing(self) -> tuple[str, ...]:
        """Each thing whose state at T cannot be named. A deploy row that
        carries no version, commit or image id (an image built with no
        `NORA_GIT_SHA`) names no code, so it is missing too."""
        out = [n for n, v in (("doctrine", self.doctrine), ("dreamer", self.dreamer))
               if v is None]
        deploy = self.deploy
        if deploy is None or not any(deploy.get(k) for k in ("version", "git_sha", "image_id")):
            out.append("deploy")
        out += [f for f, v in self.config.items() if v is None]
        return tuple(out)


@dataclass(frozen=True, slots=True)
class SnapshotPlan:
    """What a snapshot at `at` would copy. Written by nothing."""

    at: datetime
    source_revision: str | None
    rows: dict[str, int]
    history_rows: int
    in_force: InForce
    deferred: dict[str, str] = field(default_factory=lambda: dict(DEFERRED))
    excepted: tuple[str, ...] = EXCEPTED


@dataclass(frozen=True, slots=True)
class SeedReport:
    at: datetime
    copied: dict[str, int]
    #: rows an append-only child held whose parent was not held at T (an
    #: edit of a message pruned before T): not copied, counted.
    orphaned: dict[str, int]
    history_rows: int
    #: Copying a cut restores receipt membership. Registration bootstraps ready inputs later.
    replay_readiness: Literal["not_ready"] = "not_ready"


def _require_aware(at: datetime) -> None:
    if at.tzinfo is None:
        raise ValueError("`at` must be timezone-aware: system time is an instant")


async def _source_revision(conn: AsyncConnection) -> str | None:
    try:
        return (await conn.execute(sa.text(
            "SELECT version_num FROM alembic_version"
        ))).scalar_one_or_none()
    except sa.exc.DBAPIError:
        return None


async def _has_table(conn: AsyncConnection, table: str) -> bool:
    return bool((await conn.execute(
        sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f'public."{table}"'},
    )).scalar_one())


async def _read_only(conn: AsyncConnection) -> None:
    await conn.execute(sa.text(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    ))


async def _require_history(conn: AsyncConnection) -> None:
    if not await _has_table(conn, "row_history"):
        raise SnapshotRefusedError(
            "the source keeps no row_history: it predates migration "
            "0068_system_time_history, so no store can be read as of T there"
        )


async def plan(source: AsyncEngine, at: datetime) -> SnapshotPlan:
    """Count what a snapshot at `at` would copy, and read what was in force.
    Writes nothing anywhere."""
    _require_aware(at)
    async with source.connect() as conn, conn.begin():
        await _read_only(conn)
        await _require_history(conn)
        rows: dict[str, int] = {}
        for table in copied_tables():
            if table in HISTORY_TABLES:
                rows[table] = int((await conn.execute(
                    sa.select(sa.func.count()).select_from(ROW_HISTORY).where(
                        ROW_HISTORY.c.table_name == table,
                        ROW_HISTORY.c.recorded_at <= at,
                        sa.or_(ROW_HISTORY.c.superseded_at.is_(None),
                               ROW_HISTORY.c.superseded_at > at),
                        ROW_HISTORY.c.op != "delete",
                    )
                )).scalar_one())
            elif await _has_table(conn, table):
                column = APPEND_ONLY[table]
                rows[table] = int((await conn.execute(sa.text(
                    f'SELECT count(*) FROM "{table}" WHERE "{column}" <= :at'  # noqa: S608 — table and column names are module constants, never input
                ), {"at": at})).scalar_one())
        history_rows = int((await conn.execute(
            sa.select(sa.func.count()).select_from(ROW_HISTORY)
            .where(ROW_HISTORY.c.recorded_at <= at)
        )).scalar_one())
        return SnapshotPlan(
            at=at,
            source_revision=await _source_revision(conn),
            rows=rows,
            history_rows=history_rows,
            in_force=await in_force(conn, at),
        )


async def in_force(conn: AsyncConnection, at: datetime) -> InForce:
    """The doctrine, the Dreamer's corpus, each config file and the deploy
    whose load is the newest at or before `at`."""
    _require_aware(at)

    async def corpus(name: str) -> InstructionLoad | None:
        row = (await conn.execute(
            sa.select(DOCTRINE_REVISION)
            .where(DOCTRINE_REVISION.c.corpus == name,
                   DOCTRINE_REVISION.c.loaded_at <= at)
            .order_by(DOCTRINE_REVISION.c.loaded_at.desc(), DOCTRINE_REVISION.c.id.desc())
            .limit(1)
        )).one_or_none()
        if row is None:
            return None
        return InstructionLoad(
            name=name, loaded_at=row.loaded_at, content_sha256=row.content_sha256,
            files=dict(row.files), assembled_sha256=row.assembled_sha256,
        )

    async def config(name: str) -> InstructionLoad | None:
        row = (await conn.execute(
            sa.select(CONFIG_REVISION)
            .where(CONFIG_REVISION.c.file == name, CONFIG_REVISION.c.loaded_at <= at)
            .order_by(CONFIG_REVISION.c.loaded_at.desc(), CONFIG_REVISION.c.id.desc())
            .limit(1)
        )).one_or_none()
        if row is None:
            return None
        return InstructionLoad(
            name=name, loaded_at=row.loaded_at, content_sha256=row.content_sha256,
            files={name: row.content_sha256},
        )

    if not await _has_table(conn, "doctrine_revision"):
        return InForce(doctrine=None, dreamer=None,
                       config=dict.fromkeys(CONFIG_FILES), deploy=None)
    deploy = (await conn.execute(
        sa.select(DEPLOY_REVISION)
        .where(DEPLOY_REVISION.c.started_at <= at)
        .order_by(DEPLOY_REVISION.c.started_at.desc(), DEPLOY_REVISION.c.id.desc())
        .limit(1)
    )).one_or_none()
    return InForce(
        doctrine=await corpus("doctrine"),
        dreamer=await corpus("dreamer"),
        config={name: await config(name) for name in CONFIG_FILES},
        deploy=None if deploy is None else dict(deploy._mapping),
    )


async def materialise(
    source: AsyncEngine, at: datetime, out_dir: Path,
) -> tuple[InForce, tuple[Path, ...]]:
    """Write what was in force at `at` under `out_dir`: `doctrine/`,
    `dreamer/` and the three config files, from their recorded content, plus
    `in_force.json` naming each load. A subject is composed from them with
    `overrides={"doctrine.dir": out_dir/"doctrine", "dreamer.dir":
    out_dir/"dreamer"}` and the recorded `policy.toml`/`identity.toml` as
    `SubjectSpec.policy`/`identity`. Nothing is written for a corpus with no
    recorded load; `in_force.json` lists it under `missing`.
    """
    written: list[Path] = []
    _export_root(out_dir)
    async with source.connect() as conn, conn.begin():
        await _read_only(conn)
        forced = await in_force(conn, at)

        async def body(sha: str) -> str:
            content = (await conn.execute(
                sa.select(REVISION_BLOB.c.content).where(REVISION_BLOB.c.sha256 == sha)
            )).scalar_one_or_none()
            if content is None:
                raise SnapshotRefusedError(f"revision_blob {sha} is named but not held")
            return str(content)

        for load in (forced.doctrine, forced.dreamer):
            if load is None:
                continue
            root = (out_dir / load.name).resolve()
            for rel, sha in sorted(load.files.items()):
                path = (root / rel).resolve()
                if root not in path.parents:
                    raise SnapshotRefusedError(f"recorded path {rel!r} leaves {root}")
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _private_write(path, await body(sha))
                written.append(path)
        for name, load in forced.config.items():
            if load is None:
                continue
            path = out_dir / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private_write(path, await body(load.content_sha256))
            written.append(path)
    manifest = out_dir / "in_force.json"
    _private_write(manifest, json.dumps({
        "at": at.isoformat(),
        "missing": list(forced.missing()),
        "doctrine": _describe(forced.doctrine),
        "dreamer": _describe(forced.dreamer),
        "config": {n: _describe(v) for n, v in forced.config.items()},
        "deploy": None if forced.deploy is None else {
            k: (v.isoformat() if isinstance(v, datetime) else v)
            for k, v in forced.deploy.items()
        },
        "excepted": list(EXCEPTED),
    }, indent=2, ensure_ascii=False) + "\n")
    written.append(manifest)
    return forced, tuple(written)


def _export_root(out_dir: Path) -> None:
    """The export directory: created 0700, or an existing one this account
    alone can read. A link, a file or a directory others can read is refused
    rather than written into; nothing here narrows a directory someone chose."""
    try:
        st = os.lstat(out_dir)
    except FileNotFoundError:
        out_dir.mkdir(mode=0o700, parents=True)
        return
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise SnapshotRefusedError(
            f"{out_dir} must be a directory only this account can read (0700); "
            "the export holds identity and policy, so give it a fresh path"
        )
    if any(out_dir.iterdir()):
        raise SnapshotRefusedError(f"{out_dir} must be empty; use a fresh export directory")


def _private_write(path: Path, text: str) -> None:
    """Write one export file as 0600, whatever the umask. `O_NOFOLLOW` refuses
    a link at the leaf, so a planted link is never written through."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise SnapshotRefusedError(
            f"{path} cannot be written as a private file ({exc.strerror}); remove it"
        ) from exc
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        os.fchmod(fh.fileno(), 0o600)
        fh.write(text)


def _describe(load: InstructionLoad | None) -> dict[str, Any] | None:
    if load is None:
        return None
    return {
        "loaded_at": load.loaded_at.isoformat(),
        "content_sha256": load.content_sha256,
        "assembled_sha256": load.assembled_sha256,
        "files": load.files,
    }


def render_plan(shot: SnapshotPlan, *, source: str, dry_run: bool) -> list[str]:
    """The CLI's report: every restorable table's count at T, what was in
    force, and what a restore cannot hold. `source` is already redacted."""
    lines = [
        f"snapshot of {source} as of {shot.at.isoformat()}"
        + (" (dry run: nothing written)" if dry_run else ""),
        f"source migration: {shot.source_revision or 'unknown'}",
        "",
        "held at T:",
    ]
    width = max((len(t) for t in shot.rows), default=0)
    for table, count in shot.rows.items():
        lines.append(f"  {table.ljust(width)}  {count}")
    lines.append(f"  {'row_history'.ljust(width)}  {shot.history_rows} versions up to T")
    lines += ["", "in force at T:"]
    forced = shot.in_force

    def load(label: str, value: InstructionLoad | None) -> str:
        if value is None:
            return f"  {label}: UNAVAILABLE (no load recorded at or before T)"
        extra = f", served as {value.assembled_sha256[:12]}" if value.assembled_sha256 else ""
        return (
            f"  {label}: loaded {value.loaded_at.isoformat()}, "
            f"{len(value.files)} file(s), {value.content_sha256[:12]}{extra}"
        )

    lines.append(load("doctrine", forced.doctrine))
    lines.append(load("dreamer", forced.dreamer))
    for name, value in forced.config.items():
        lines.append(load(name, value))
    if forced.deploy is None:
        lines.append("  deploy: UNAVAILABLE (no start recorded at or before T)")
    else:
        d = forced.deploy
        lines.append(
            f"  deploy: started {d['started_at'].isoformat()}, manifest {d['manifest_status']}, "
            f"version {d['version'] or '-'}, commit {d['git_sha'] or '-'}, "
            f"image {d['image_id'] or '-'}"
        )
    lines += ["", "not restorable:"]
    lines += [f"  {e}" for e in shot.excepted]
    deferred = ", ".join(f"{t} (step {step})" for t, step in shot.deferred.items())
    lines.append(f"  left empty: {deferred}")
    return lines


def _same_database(a: str, b: str) -> bool:
    ua, ub = make_url(a), make_url(b)
    return (ua.host, ua.port, ua.database) == (ub.host, ub.port, ub.database)


async def _target_columns(conn: AsyncConnection, table: str) -> list[tuple[str, str | None, bool]]:
    """(name, default expression, not-null) of each column, in table order.

    GENERATED columns (`is_generated = 'ALWAYS'`) are not insertable:
    Postgres refuses an explicit value for them, and their value is
    derived from the columns the expression reads anyway. A column the
    contract wants WRITABLE (`due_tick`, the eligibility authority a
    restore must carry) is a real stored column: the insert names it, and
    `BACKFILLED` coalesces the derivation for an image that predates it.
    """
    rows = (await conn.execute(sa.text(
        "SELECT column_name, column_default, is_nullable = 'NO' "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = :t "
        "AND is_generated = 'NEVER' ORDER BY ordinal_position"
    ), {"t": table})).all()
    return [(r[0], r[1], bool(r[2])) for r in rows]


#: Columns a migration added AFTER history began (0068) whose value a
#: pre-migration image cannot carry, keyed `(table, column)` to the
#: expression the migration gave every existing row — read against the
#: image's OWN fields (`r.` qualifies the jsonb recordset row). The target
#: column has no default to read back, so without this an image recorded
#: before the migration restores the column as NULL: for a NOT NULL column
#: the whole table's insert is refused; for `due_tick` the restored row's
#: deadline silently never arrives. One entry per
#: `alter_column(..., server_default=None)` or added-without-default column
#: on a copied table;
#: `tests/architecture/test_restore_knows_every_dropped_backfill.py` holds the
#: list to the migrations.
BACKFILLED: dict[tuple[str, str], str] = {
    # 0094_compute_jobs_generic_outbox: "every existing row is `legacy`".
    ("compute_jobs", "kind"): "'legacy'::text",
    ("compute_jobs", "payload"): "'{}'::jsonb",
    # 0150_due_ticks: the writable eligibility authority — the tick the
    # image's own instant proves, the CHECK's derivation verbatim.
    ("reminders", "due_tick"): (
        "(ceil((extract(epoch from (r.\"due_at\" - "
        "'1970-01-01 00:00:00+00'::timestamptz)) * 1000) / 60000))::bigint"
    ),
    ("stimulus", "due_tick"): (
        "CASE WHEN r.\"due_ms\" IS NULL THEN NULL ELSE (r.\"due_ms\" / 60000) "
        "+ CASE WHEN mod(r.\"due_ms\", 60000) > 0 THEN 1 ELSE 0 END END"
    ),
}


def _insert_sql(
    table: str, columns: list[tuple[str, str | None, bool]], *,
    images: str = "jsonb_array_elements(CAST(:rows AS jsonb)) AS j(image)",
) -> str:
    """`INSERT ... SELECT` from a JSON array of row images.

    A column with a default reads its default where the image has no key for
    it: an image recorded before a later migration added the column holds no
    key, and the migration's own default is what such a row got. That holds
    for a column a later migration made nullable too; a NULL the image does
    record stays NULL. A NOT NULL column also reads its default for a NULL.
    A column whose migration dropped its backfill default reads the backfill
    instead (`BACKFILLED`), for the same reason.
    A foreign key to ANOTHER table keeps only the rows whose parent is
    already there (parents are copied first); `seed` counts what it drops.
    """
    names = ", ".join(f'"{c}"' for c, _, _ in columns)
    exprs = []
    for name, default, not_null in columns:
        if (table, name) in BACKFILLED:
            exprs.append(f'coalesce(r."{name}", {BACKFILLED[(table, name)]})')
        elif default is None or default.startswith("nextval("):
            exprs.append(f'r."{name}"')
        elif not_null:
            exprs.append(f'coalesce(r."{name}", {default})')
        else:
            exprs.append(
                f"CASE WHEN jsonb_exists(j.image, '{name}') THEN r.\"{name}\" ELSE {default} END"
            )
    guards = []
    for constraint in METADATA.tables[table].foreign_key_constraints:
        parent = constraint.referred_table.name
        if parent == table:
            continue
        fields = constraint.elements
        nulls = (" AND " if constraint.match == "FULL" else " OR ").join(
            f'r."{fk.parent.name}" IS NULL' for fk in fields
        )
        match = " AND ".join(f'p."{fk.column.name}" = r."{fk.parent.name}"' for fk in fields)
        guards.append(
            f'(({nulls}) OR EXISTS (SELECT 1 FROM "{parent}" p WHERE {match}))'  # noqa: S608
        )
    where = f" WHERE {' AND '.join(guards)}" if guards else " WHERE true"
    return (
        f'INSERT INTO "{table}" ({names}) SELECT {", ".join(exprs)} '  # noqa: S608 — table and column names are module constants, never input
        f'FROM {images}, '
        f'jsonb_populate_record(NULL::"{table}", j.image) AS r{where}'
    )


def _self_referencing(table: str) -> bool:
    return any(fk.column.table.name == table for fk in METADATA.tables[table].foreign_keys)


async def _reset_sequences(
    conn: AsyncConnection, table: str, *, preserve_position: bool = False,
) -> None:
    serials = (await conn.execute(sa.text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = :t "
        "AND (is_identity = 'YES' OR column_default LIKE 'nextval(%')"
    ), {"t": table})).scalars().all()
    relation = sa.table(table, schema="public")
    for column in serials:
        # Catalog names are identifiers, not SQL: let the dialect escape them.
        maximum: sa.ColumnElement[int] = sa.func.max(sa.column(column))
        if preserve_position:
            sequence = sa.func.pg_get_serial_sequence(sa.bindparam("t"), sa.bindparam("c"))
            maximum = sa.func.greatest(maximum, sa.func.pg_sequence_last_value(
                sa.cast(sequence, REGCLASS),
            ))
        await conn.execute(
            sa.select(sa.func.setval(
                sa.func.pg_get_serial_sequence(sa.bindparam("t"), sa.bindparam("c")),
                maximum,
            )).select_from(relation).having(maximum.is_not(None)),
            {"t": conn.dialect.identifier_preparer.format_table(relation), "c": column},
        )


async def _refuse_a_target_that_holds_rows(conn: AsyncConnection) -> None:
    held = []
    for table in (*copied_tables(), "row_history", "stimulus_pending"):
        if (await conn.execute(sa.text(f'SELECT EXISTS (SELECT 1 FROM "{table}")'))).scalar_one():  # noqa: S608 — table and column names are module constants, never input
            held.append(table)
    if held:
        raise SnapshotRefusedError(
            "the target already holds rows in " + ", ".join(held)
            + "; a snapshot is copied into an empty migrated database "
            "(a fresh sandbox), never merged into one"
        )


async def seed(
    source: AsyncEngine, target: AsyncEngine, at: datetime, *,
    revocations: RestoreRevocations | None = None,
) -> SeedReport:
    """Copy every restorable store as of `at` from `source` into `target`.

    `target` must be a different, migrated database whose restorable tables
    are empty. One transaction on each side: the source's read-only and
    REPEATABLE READ, the target's with history capture off; a failure leaves
    the target as it was.
    """
    _require_aware(at)
    if _same_database(
        source.url.render_as_string(hide_password=False),
        target.url.render_as_string(hide_password=False),
    ):
        raise SnapshotRefusedError("the target is the source; a snapshot never writes the source")
    copied: dict[str, int] = {}
    orphaned: dict[str, int] = {}
    async with source.connect() as src, src.begin(), target.connect() as dst, dst.begin():
        await _read_only(src)
        await _require_history(src)
        source_revision = await _source_revision(src)
        target_revision = await _source_revision(dst)
        if source_revision != target_revision:
            raise SnapshotRefusedError(
                f"the source is at migration {source_revision!r} and the target at "
                f"{target_revision!r}; a snapshot copies rows between one schema only"
            )
        await dst.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await _refuse_a_target_that_holds_rows(dst)
        try:
            overlay = revocations if revocations is not None else await read_revocations_in(src)
            await install_revocations_in(dst, overlay, held_rows_loaded=False)
        except RevocationsUnavailableError as exc:
            raise SnapshotRefusedError(str(exc)) from exc
        computed = AggregateWrites(SqlCognitiveGraph(target), None)
        for table in copied_tables():
            if table in APPEND_ONLY and not await _has_table(src, table):
                continue
            columns = await _target_columns(dst, table)
            sql = sa.text(_insert_sql(table, columns))
            batch = 1_000_000 if _self_referencing(table) else 1000
            reader = (
                as_of(src, table, at, batch=batch) if table in HISTORY_TABLES
                else append_only_as_of(src, table, at, batch=batch)
            )
            offered = inserted = 0
            async for rows in reader:
                offered += len(rows)
                if table.startswith("rollup_") and "graph_id" in METADATA.tables[table].c:
                    await _register_old_rollup_images(dst, computed, METADATA.tables[table], rows)
                result = await dst.execute(sql, {"rows": json.dumps(rows, default=str)})
                inserted += int(result.rowcount or 0)
            copied[table] = inserted
            if offered != inserted:
                orphaned[table] = offered - inserted
            await _reset_sequences(dst, table)
        history_rows = await _copy_history(src, dst, at)
        try:
            await restore_routes(dst)
        except RegistryRoutesUnavailableError as exc:
            raise SnapshotRefusedError(str(exc)) from exc
        await restore_receipt_inputs(dst)
        await rebuild_claim_revocations(dst)
        await install_rollup_revocations_in(dst, overlay)
        await _rebuild_derived(dst)
    return SeedReport(at=at, copied=copied, orphaned=orphaned, history_rows=history_rows)


async def _register_old_rollup_images(
    dst: AsyncConnection, computed: AggregateWrites, table: sa.Table, rows: list[dict[str, Any]],
) -> None:
    for row in rows:
        if row.get("graph_id") is None and row.get("unit") is not None:
            row.update(await computed.annotate(
                dst, table, row, unit=row["unit"], key=rollup_key(table, row),
                asserted_at=datetime.fromisoformat(row["recorded_at"]), live=False,
            ))


async def _rebuild_derived(dst: AsyncConnection) -> None:
    """Rebuild `stimulus_pending` on the restored rows: it is DERIVED state —
    the «not permanently consumed» set `view` walks — not restorable state,
    so nothing copies it; it is recomputed once, exactly as `view` would
    lazily seed it: a mode sentinel plus every live stimulus not CONSUMED in
    that `(unit, mode)` — claimed by a `closed` wake, or by an untracked one
    (already the watermark, never releasable), in either case not failed."""
    # Media items too: one whose versions postdate the cut (a backfill) is not copied.
    await derive_media_items(dst)
    await dst.execute(sa.text(
        "INSERT INTO stimulus_pending (unit, mode, stimulus_id)"
        " SELECT s.unit, m.mode, s.id FROM stimulus s"
        " JOIN (SELECT DISTINCT unit, mode FROM cognition_wake"
        "       UNION SELECT DISTINCT unit, 'live' FROM stimulus) m"
        "   ON m.unit = s.unit"
        " WHERE NOT EXISTS (SELECT 1 FROM stimulus_retraction r"
        "                   WHERE r.stimulus_id = s.id)"
        "   AND NOT EXISTS ("
        "     SELECT 1 FROM stimulus_claim c"
        "     JOIN cognition_wake w ON w.id = c.wake_id"
        "     WHERE c.stimulus_id = s.id AND w.unit = s.unit AND w.mode = m.mode"
        "       AND (w.tracked = 0 OR EXISTS ("
        "         SELECT 1 FROM cognition_wake_outcome o"
        "         WHERE o.wake_id = w.id AND o.outcome = 'closed'))"
        "       AND NOT EXISTS ("
        "         SELECT 1 FROM cognition_wake_outcome o2"
        "         WHERE o2.wake_id = w.id AND o2.outcome <> 'closed'))"
        " ON CONFLICT (unit, mode, stimulus_id) DO NOTHING"
    ))
    await dst.execute(sa.text(
        "INSERT INTO stimulus_pending (unit, mode, stimulus_id)"
        " SELECT unit, mode, 0 FROM ("
        "  SELECT DISTINCT unit, mode FROM cognition_wake"
        "  UNION SELECT DISTINCT unit, 'live' FROM stimulus) m"
        " ON CONFLICT (unit, mode, stimulus_id) DO NOTHING"
    ))


async def _copy_history(src: AsyncConnection, dst: AsyncConnection, at: datetime) -> int:
    """`row_history` up to `at`, supersessions after `at` cleared: the
    sandbox's chain is the source's chain as it stood at `at`."""
    cleared = sa.case((ROW_HISTORY.c.superseded_at > at, None),
                      else_=ROW_HISTORY.c.superseded_at)
    cleared_by = sa.case((ROW_HISTORY.c.superseded_at > at, None),
                         else_=ROW_HISTORY.c.superseded_by)
    stmt = (
        sa.select(
            ROW_HISTORY.c.id, ROW_HISTORY.c.table_name, ROW_HISTORY.c.row_key,
            ROW_HISTORY.c.op, ROW_HISTORY.c.image, ROW_HISTORY.c.recorded_at,
            cleared.label("superseded_at"), cleared_by.label("superseded_by"),
        )
        .where(ROW_HISTORY.c.recorded_at <= at)
        .order_by(ROW_HISTORY.c.id)
    )
    total = 0
    result = await src.stream(stmt)
    async for part in result.partitions(2000):
        rows: list[Mapping[str, Any]] = [dict(r._mapping) for r in part]
        await dst.execute(sa.insert(ROW_HISTORY), rows)
        total += len(rows)
    await _reset_sequences(dst, "row_history")
    return total
