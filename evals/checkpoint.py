"""Replay checkpoints: a trial's database copy saved at the end of a window.

A prefix case saves its trial's copy under a name; later cases clone it instead of the
saved database, so the costly prefix of history runs once. The copy lives beside the
source on the evaluation Postgres; its database comment records which build cut it, for
which case, and at what instants.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.subject.circle import create_sql_engine
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.past_reflections import recorded_reflection
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import verify_saved_database_revision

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
    generation: str | None = None
    #: Lived without a model: no trial that asks one may go on from it.
    offline: bool = False


def checkpoint_database(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError("checkpoint name must be lowercase letters, digits and _ (max 40)")
    return _PREFIX + name


async def verify_replay_sources(source_url: str, saved: str, cases: Iterable[Case]) -> None:
    """Refuse an incompatible plan before even its first independent case can run."""
    cases = tuple(cases)
    # A part of a story keeps its state for the parts of the same plan that go on from it.
    kept = {s.checkpoint for case in cases for s in case.stimuli if s.story is not None}
    for name in sorted(filter(None, kept)):
        if await _record(source_url, name) is not None:
            raise EvidenceError(
                f"the state {name!r} is kept already: leave the case that makes it out of the plan")
    sources = {saved: None}
    for case in cases:
        if case.from_checkpoint is not None and case.from_checkpoint not in kept:
            sources[checkpoint_database(case.from_checkpoint)] = None
        for stimulus in case.stimuli:
            if stimulus.reflection is not None:
                cut = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
                await recorded_reflection(_url(source_url, saved), stimulus.reflection, cut)
    for database in sources:
        try:
            await verify_saved_database_revision(source_url, database)
        except EvidenceError as exc:
            raise EvidenceError(f"{database!r}: {exc}") from exc


def _url(source_url: str, database: str) -> str:
    return make_url(source_url).set(database=database).render_as_string(hide_password=False)


async def save_checkpoint(
    source_url: str, trial_url: str, name: str, checkpoint: Checkpoint, *,
    replace_existing: bool = False,
) -> bool:
    """Publish a finished trial copy, keeping the existing checkpoint by default."""
    target = checkpoint_database(name)
    trial = make_url(trial_url).database
    if trial is None:
        raise ValueError("checkpoint trial URL must name a database")
    generation = uuid4().hex
    staged = f"nora_eval_stage_{generation}"
    comment = json.dumps(asdict(checkpoint), sort_keys=True).replace("'", "''")
    admin = create_sql_engine(_url(source_url, "postgres"))
    quote = admin.dialect.identifier_preparer.quote_identifier
    try:
        async with admin.connect() as conn:
            key = sa.func.hashtextextended(target, 0)
            # The host's file lock does not cover other clients of this Postgres.
            await conn.execute(sa.select(sa.func.pg_advisory_lock(key)))
            try:
                exists = await conn.scalar(sa.text(
                    "SELECT 1 FROM pg_database WHERE datname = :name"), {"name": target})
                if exists and not replace_existing:
                    return False
                await conn.commit()
                async with sandbox_database(source_url, template=trial, name=staged), conn.begin():
                    await conn.execute(sa.text(
                        f"COMMENT ON DATABASE {quote(staged)} IS '{comment}'"))
                    if exists:
                        backup = f"nora_eval_old_{generation}"
                        await conn.execute(sa.text(
                            f"ALTER DATABASE {quote(target)} RENAME TO {quote(backup)}"))
                    await conn.execute(sa.text(
                        f"ALTER DATABASE {quote(staged)} RENAME TO {quote(target)}"))
                    if exists:
                        await conn.execute(sa.text(
                            f"ALTER DATABASE {quote(backup)} RENAME TO {quote(staged)}"))
            finally:
                await conn.execute(sa.select(sa.func.pg_advisory_unlock(key)))
    finally:
        await admin.dispose()
    return True


async def _record(source_url: str, name: str) -> sa.Row[Any] | None:
    admin = create_sql_engine(_url(source_url, "postgres"), autocommit=True)
    try:
        async with admin.connect() as conn:
            return (await conn.execute(sa.text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                "WHERE datname = :name"), {"name": checkpoint_database(name)})).one_or_none()
    finally:
        await admin.dispose()


async def read_checkpoint(source_url: str, name: str) -> Checkpoint:
    """The named checkpoint's record; a missing or unreadable one is an evidence error."""
    row = await _record(source_url, name)
    if row is None:
        raise EvidenceError(f"checkpoint {name!r} not found")
    try:
        record = json.loads(row[0] or "")
        point = Checkpoint(**record)
        if not (isinstance(point.build, str) and isinstance(point.case, str)
                and type(point.until_ms) is int and type(point.instant_ms) is int
                and isinstance(point.run, str) and point.instant_ms >= point.until_ms
                and (point.generation is None or isinstance(point.generation, str))
                and type(point.offline) is bool):
            raise TypeError
    except (TypeError, ValueError):
        raise EvidenceError(f"checkpoint {name!r} record unreadable") from None
    return point


@asynccontextmanager
async def checkpoint_start(
    source_url: str, case: Case, *, live: bool = False,
) -> AsyncIterator[datetime]:
    """Use and record the checkpoint only when it stays stable across the clone."""
    assert case.from_checkpoint is not None
    point = await read_checkpoint(source_url, case.from_checkpoint)
    # The case's window must continue where the checkpoint's window ended.
    if point.until_ms != case.anchor.before_ms:
        raise EvidenceError(
            f"checkpoint {case.from_checkpoint!r} ends at {point.until_ms}, "
            f"case anchor is {case.anchor.before_ms}")
    if live and point.offline:
        raise EvidenceError(
            f"checkpoint {case.from_checkpoint!r} was lived without a model: drop it and live it")
    yield datetime.fromtimestamp(point.instant_ms / 1000, UTC)
    if point != await read_checkpoint(source_url, case.from_checkpoint):
        raise EvidenceError(f"checkpoint {case.from_checkpoint!r} changed during restore")
    if (evidence := current()) is not None:
        evidence.record("trial.checkpoint", name=case.from_checkpoint, **asdict(point))


async def save_trial_checkpoint(
    source_url: str, build: str | None, case: Case, database_url: str, now: datetime, *,
    passed: bool, replace_existing: bool = False, offline: bool = False,
) -> None:
    """Cut a passing trial's copy as its last stimulus's checkpoint; a later case starts there."""
    last = case.stimuli[-1]
    evidence = current()
    assert evidence is not None
    if last.checkpoint is None or not passed:
        return
    assert last.ends_ms is not None
    if build is None:
        raise EvidenceError("checkpoint: the run's build SHA is unknown")
    point = Checkpoint(build=build, case=case.id, until_ms=last.ends_ms,
                       instant_ms=int(now.timestamp() * 1000), run=evidence.run_id,
                       generation=uuid4().hex, offline=offline)
    if await save_checkpoint(source_url, database_url, last.checkpoint, point,
                             replace_existing=replace_existing):
        evidence.record("checkpoint.saved", name=last.checkpoint, **asdict(point))
