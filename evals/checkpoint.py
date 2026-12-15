"""Replay checkpoints: a trial's database copy saved at the end of a window.

A prefix case saves its trial's copy under a name; later cases clone it instead of the
saved database, so the costly prefix of history runs once. The copy lives beside the
source on the evaluation Postgres; its database comment records which build cut it, for
which case, and at what instants.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from nora.subject.eval_evidence import EvidenceError, current

if TYPE_CHECKING:
    from evals.case import Case

_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_PREFIX = "nora_eval_ckpt_"


@dataclass(frozen=True, slots=True)
class Checkpoint:
    build: str
    case: str
    #: The end of the window the copy was cut after; a case starting here anchors at it.
    until_ms: int
    #: The semantic clock when the copy was cut; every row in it is stamped at or before it.
    instant_ms: int
    run: str


def checkpoint_database(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError("checkpoint name must be lowercase letters, digits and _ (max 40)")
    return _PREFIX + name


def _url(source_url: str, database: str) -> str:
    return make_url(source_url).set(database=database).render_as_string(hide_password=False)


async def save_checkpoint(
    source_url: str, trial_url: str, name: str, checkpoint: Checkpoint,
) -> None:
    """Copy the finished trial's database to the named checkpoint, replacing any earlier one."""
    target = checkpoint_database(name)
    trial = make_url(trial_url).database
    comment = json.dumps(asdict(checkpoint), sort_keys=True).replace("'", "''")
    admin = create_async_engine(_url(source_url, "postgres"), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    try:
        async with admin.connect() as conn:
            # Postgres copies only a database nobody is connected to.
            await conn.execute(sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :t AND pid <> pg_backend_pid()"), {"t": trial})
            await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quote(target)} WITH (FORCE)"))
            await conn.execute(sa.text(
                f"CREATE DATABASE {quote(target)} TEMPLATE {quote(str(trial))} "
                "STRATEGY = FILE_COPY"))
            # A copy without this comment reads as unreadable, never as a checkpoint.
            await conn.execute(sa.text(f"COMMENT ON DATABASE {quote(target)} IS '{comment}'"))
    finally:
        await admin.dispose()


async def read_checkpoint(source_url: str, name: str) -> Checkpoint:
    """The named checkpoint's record; a missing or unreadable one is an evidence error."""
    admin = create_async_engine(_url(source_url, "postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            row = (await conn.execute(sa.text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname = :name"), {"name": checkpoint_database(name)})).one_or_none()
    finally:
        await admin.dispose()
    if row is None:
        raise EvidenceError(f"checkpoint {name!r} not found")
    try:
        record = json.loads(row[0])
        point = Checkpoint(**record)
        if not (isinstance(point.build, str) and isinstance(point.case, str)
                and type(point.until_ms) is int and type(point.instant_ms) is int
                and isinstance(point.run, str) and point.instant_ms >= point.until_ms):
            raise TypeError
    except (TypeError, ValueError):
        raise EvidenceError(f"checkpoint {name!r} record unreadable") from None
    return point


async def checkpoint_start(source_url: str, case: Case) -> datetime:
    """The instant a checkpoint case's clock starts at, recorded for the trial's receipt."""
    assert case.from_checkpoint is not None
    point = await read_checkpoint(source_url, case.from_checkpoint)
    # The case's window must continue where the checkpoint's window ended.
    if point.until_ms != case.anchor.before_ms:
        raise EvidenceError(
            f"checkpoint {case.from_checkpoint!r} ends at {point.until_ms}, "
            f"case anchor is {case.anchor.before_ms}")
    if (evidence := current()) is not None:
        evidence.record("trial.checkpoint", name=case.from_checkpoint, **asdict(point))
    return datetime.fromtimestamp(point.instant_ms / 1000, UTC)


async def save_trial_checkpoint(
    source_url: str, build: str | None, case: Case, database_url: str, now: datetime, *,
    model_failed: bool,
) -> None:
    """Cut the finished trial's copy as its last stimulus's checkpoint, unless a model failed."""
    last = case.stimuli[-1]
    evidence = current()
    assert evidence is not None
    if last.checkpoint is None or model_failed:
        return
    assert last.window is not None and last.window.until_ms is not None
    if build is None:
        raise EvidenceError("checkpoint: the run's build SHA is unknown")
    point = Checkpoint(build=build, case=case.id, until_ms=last.window.until_ms,
                       instant_ms=int(now.timestamp() * 1000), run=evidence.run_id)
    await save_checkpoint(source_url, database_url, last.checkpoint, point)
    evidence.record("checkpoint.saved", name=last.checkpoint, **asdict(point))
