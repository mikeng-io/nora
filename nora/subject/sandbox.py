"""Read a frozen clone through a server-enforced read-only connection, never production. Disposable
case databases retain real room IDs and policy. Freeze time to preserve displayed ages. Four-tier
extraction flattens quotes, reopens notes and omits media because synthetic digests would
disagree with handles. Use full restores for all restorable rows and IDs."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import re
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from nora.agent.prefill import render_transcript
from nora.documents.check import check_document
from nora.domain.culture import CultureRevision
from nora.domain.documents import RevisionIn
from nora.domain.media_join import MediaJoin
from nora.domain.models import TranscriptRow
from nora.domain.notes import Note, NoteRevision
from nora.domain.reminders import Reminder, ReminderState
from nora.infra.sql import create_readonly_sql_engine, create_sql_engine, history
from nora.infra.sql.migrations_runner import (
    SourceRevisionMismatchError,
    current_revision,
    head_revision,
    revision_is_known,
    run_migrations,
    sync_url_for,
)
from nora.infra.sql.room_roster import ROOM_ROSTER
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.snapshot import Snapshot, snapshot
from nora.persons import Persons

from .knowledge import AccountSeed, Knowledge, Message, NoteSeed, ReminderSeed, know
from .obtain import Subject
from .run_id import new_run_id
from .sandbox_restore import (
    bind_renumbered_cut,
    require_renumberable_cut,
    require_revocation_authority,
    verify_restored_cut,
)
from .sandbox_restore import sandbox_as_of as sandbox_as_of

__all__ = [
    "EVAL_HOST_LOCK", "EvalLockHeldError", "Sandboxed", "SharedDatabaseMutatedError",
    "SharedDatabaseVersions", "SourceRevisionMismatchError", "as_knowledge",
    "assert_shared_databases_unchanged", "close_private_blank_templates", "eval_host_lock",
    "judge_source", "refuse_if_source_diverges_from_head",
    "restored_room", "sandbox_as_of", "sandbox_database", "sandbox_from_snapshot",
    "shared_database_versions",
    "sweep_stale_private_blank_templates",
]

_HOUR_MS = 3_600_000

# Resolve the shared host lock at call time for isolation. Reusing the outer wrapper's flock in its
# child would reject every wrapped run.
EVAL_HOST_LOCK = Path("/tmp/nora-eval-run.lock")  # noqa: S108 — one host-wide lock by design


class EvalLockHeldError(RuntimeError):
    """Another eval run on this host holds `EVAL_HOST_LOCK`."""


@contextlib.contextmanager
def eval_host_lock(*, inherited: int | None = None) -> Iterator[int]:
    """Acquire exclusively without waiting and always release on exit. Concurrent setup and source
    reads against shared databases would invalidate measurements."""
    # ponytail: an advisory flock on one host; a second host has its own lock.
    fd = (os.dup(inherited) if inherited is not None else
          os.open(EVAL_HOST_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    try:
        try:
            if inherited is not None and not os.path.samefile(fd, EVAL_HOST_LOCK):
                raise EvalLockHeldError("restore diagnostic inherited the wrong lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise EvalLockHeldError(
                f"another eval run holds {EVAL_HOST_LOCK}; wait for it to finish"
            ) from exc
        yield fd
    finally:
        os.close(fd)  # closing the descriptor drops the flock

# Cache migrated URLs because even a no-op migration opens sessions that prevent Postgres template
# cloning.
_migrated: set[str] = set()


def _maintenance(url: str) -> str:
    """The same server's `postgres` database — where `CREATE DATABASE` runs."""
    return _sibling(url, "postgres")


def _sibling(url: str, name: str) -> str:
    # `render_as_string`, not `str()`: SQLAlchemy's `URL.__str__` masks the
    # password as `***`, and a URL rendered that way authenticates as nobody.
    return make_url(url).set(database=name).render_as_string(hide_password=False)


# Reuse one private copy per source for the whole run when the shared revision differs. Track it
# separately so reentry returns the same name and cleanup drops it once.
_private_blanks: dict[str, str] = dict()  # noqa: C408


async def _blank_template(
    source_url: str, *, migrate_blank: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    """Migrate only new or private templates. Other checkouts may not recognize our revision."""
    name = f"{make_url(source_url).database}_blank"
    url = _sibling(source_url, name)
    # Reuse the run's copy across cases to pay migration costs only once.
    if url in _migrated:
        return _private_blanks.get(source_url, name)

    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    try:
        async with admin.connect() as conn:
            exists = (await conn.execute(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name},
            )).scalar()
            if not exists:
                await conn.execute(sa.text(f"CREATE DATABASE {quote(name)}"))
    finally:
        await admin.dispose()

    if not exists:
        # First-ever establishment. Nothing else depends on this database
        # yet, so migrating it in place is the baseline, not a divergence.
        await _migrate_new_blank(url, migrate_blank)
        _migrated.add(url)
        return name

    current = (current_revision(url) if migrate_blank is None
               else await asyncio.to_thread(current_revision, url))
    local_head = head_revision()
    if current == local_head:
        _migrated.add(url)
        return name

    # On divergence migrate only a private clone. Include creation time in its name so cleanup can
    # distinguish abandoned copies because pg_database has no creation timestamp.
    private_name = f"{name}_run_{new_run_id()}"
    private_url = _sibling(source_url, private_name)
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :t AND pid <> pg_backend_pid()"
            ), {"t": name})
            await conn.execute(sa.text(
                f"CREATE DATABASE {quote(private_name)} TEMPLATE {quote(name)} STRATEGY = FILE_COPY"
            ))
    finally:
        await admin.dispose()
    await _migrate_new_blank(private_url, migrate_blank)
    _migrated.add(url)
    _private_blanks[source_url] = private_name
    return private_name


async def _migrate_new_blank(
    url: str, migrate_blank: Callable[[str], Awaitable[None]] | None,
) -> None:
    if migrate_blank is None:
        run_migrations(url)
        return
    try:
        await migrate_blank(url)
    except (Exception, asyncio.CancelledError):
        admin = create_async_engine(_maintenance(url), isolation_level="AUTOCOMMIT")
        name = admin.dialect.identifier_preparer.quote_identifier(make_url(url).database or "")
        try:
            async with admin.connect() as conn:
                await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        finally:
            await admin.dispose()
        raise


async def close_private_blank_templates() -> None:
    """Drop private templates once at run end because cases share them. Attempt every drop
    independently so a cleanup failure neither stops the rest nor changes the measurement."""
    for source_url, private_name in list(_private_blanks.items()):
        admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
        quote = admin.dialect.identifier_preparer.quote_identifier
        try:
            async with admin.connect() as conn:
                with contextlib.suppress(Exception):
                    await conn.execute(sa.text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :t AND pid <> pg_backend_pid()"
                    ), {"t": private_name})
                    await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quote(private_name)}"))
        finally:
            await admin.dispose()
        del _private_blanks[source_url]
        _migrated.discard(_sibling(source_url, f"{make_url(source_url).database}_blank"))


# Six hours exceeds ordinary run duration, protecting live private copies from startup cleanup.
STALE_PRIVATE_BLANK_AFTER = timedelta(hours=6)

# Anchor the run ID suffix at the end to reject ambiguous database names.
_PRIVATE_BLANK_RUN = re.compile(r"_run_(\d{8}T\d{6})-[0-9a-f]+$")


def _private_blank_created_at(name: str) -> datetime | None:
    """Parse creation time from the run suffix. None means unknown and unsafe to sweep."""
    match = _PRIVATE_BLANK_RUN.search(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


async def sweep_stale_private_blank_templates(
    source_url: str, *, older_than: timedelta = STALE_PRIVATE_BLANK_AFTER,
    now: datetime | None = None,
) -> tuple[str, ...]:
    """Sweep abandoned templates at startup because hard kills bypass teardown. Require proven age
    and no connections, checking activity last to minimize races; a live run's private template
    has zero connections between clones. Continue after individual failures."""
    cutoff = (now or datetime.now(UTC)) - older_than
    blank = f"{make_url(source_url).database}_blank"
    pattern = f"{blank}_run_%"
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    swept: list[str] = []
    try:
        async with admin.connect() as conn:
            names = (await conn.execute(
                sa.text("SELECT datname FROM pg_database WHERE datname LIKE :p"),
                {"p": pattern},
            )).scalars().all()
            for name in names:
                created = _private_blank_created_at(name)
                if created is None or created >= cutoff:
                    continue
                active = (await conn.execute(sa.text(
                    "SELECT 1 FROM pg_stat_activity WHERE datname = :n "
                    "AND pid <> pg_backend_pid() LIMIT 1"
                ), {"n": name})).scalar()
                if active:
                    continue
                with contextlib.suppress(Exception):
                    await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quote(name)}"))
                    swept.append(name)
    finally:
        await admin.dispose()
    return tuple(swept)


def _exists(url: str) -> bool:
    """Check through postgres because a failed direct connection cannot prove absence."""
    admin = sa.create_engine(sync_url_for(_maintenance(url)))
    try:
        with admin.connect() as conn:
            return bool(conn.execute(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :n"),
                {"n": make_url(url).database},
            ).scalar())
    finally:
        admin.dispose()


@dataclass(frozen=True, slots=True)
class SharedDatabaseVersions:
    """Both shared eval databases' alembic versions at one instant — what
    `refuse_if_source_diverges_from_head` and the run-start/run-end guard
    (`assert_shared_databases_unchanged`) compare against."""

    #: `nora_eval`-shaped: the clone every session reads, never written.
    source_rev: str | None
    #: `nora_eval_blank`-shaped. `None` means the template does not exist
    #: yet — not a divergence, since nothing has been established to
    #: diverge from.
    blank_rev: str | None


def shared_database_versions(source_url: str) -> SharedDatabaseVersions:
    """Read both shared Alembic versions at run boundaries without locking or upgrading so the probe
    cannot cause a change."""
    blank_url = _sibling(source_url, f"{make_url(source_url).database}_blank")
    return SharedDatabaseVersions(
        source_rev=current_revision(source_url),
        blank_rev=current_revision(blank_url) if _exists(blank_url) else None,
    )


class SharedDatabaseMutatedError(RuntimeError):
    """Report changes to existing shared database revisions independently of migration guards. Any
    observed change fails the run."""


def assert_shared_databases_unchanged(
    source_url: str, before: SharedDatabaseVersions,
) -> None:
    """Reject any source or established template revision change. Only a template moving from None
    to its initial baseline is safe because no other session depended on it."""
    after = shared_database_versions(source_url)
    problems: list[str] = []
    if after.source_rev != before.source_rev:
        problems.append(
            f"source moved from {before.source_rev!r} to {after.source_rev!r}"
        )
    if before.blank_rev is not None and after.blank_rev != before.blank_rev:
        problems.append(
            f"template moved from {before.blank_rev!r} to {after.blank_rev!r}"
        )
    if problems:
        raise SharedDatabaseMutatedError(
            "this run changed a database every eval session on the host "
            "shares, which must never happen: " + "; ".join(problems)
        )


# Share SourceRevisionMismatchError with snapshot reads in the lower SQL layer so missing columns or
# tables and preflight failures use the same type.
def refuse_if_source_diverges_from_head(source_url: str) -> None:
    """Reject absent or unknown revisions. A linear chain makes known older revisions safe to try
    because many changes leave reads intact. Snapshot raises the same error with both revisions
    on missing tables or columns."""
    source_rev = current_revision(source_url)
    local_head = head_revision()
    if source_rev == local_head:
        return
    if source_rev is not None and revision_is_known(source_rev):
        return  # BEHIND head — allowed; `snapshot()` covers the rest
    raise SourceRevisionMismatchError(
        f"source at {source_rev!r}, branch at {local_head!r}: the source is "
        "ahead of this checkout's migration head (or carries no revision "
        "this checkout recognizes at all). Refresh the source (`make "
        "eval-source`) or run on a branch at the source's head. The source "
        "is read-only; this run will not migrate it either way."
    )


@contextlib.asynccontextmanager
async def sandbox_database(
    source_url: str, *, template: str | None = None, name: str | None = None,
    disconnect_template: bool = True,
    migrate_blank: Callable[[str], Awaitable[None]] | None = None,
) -> AsyncGenerator[str]:
    """Clone a migrated template beside the source and attempt a drop on exit."""
    if template is None:
        template = await _blank_template(source_url, migrate_blank=migrate_blank)
    name = name or f"{make_url(source_url).database}_sb_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    created = False

    async def drop() -> None:
        quoted = admin.dialect.identifier_preparer.quote_identifier(name)
        async with admin.connect() as conn:
            await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quoted} WITH (FORCE)"))

    try:
        # A pooled connection prevents Postgres from cloning a template.
        async with admin.connect() as conn:
            if disconnect_template:
                await conn.execute(sa.text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :t AND pid <> pg_backend_pid()"
                ), {"t": template})
            # CREATE runs in autocommit. Learn whether it succeeded before unwinding a cancel.
            creation = asyncio.create_task(conn.execute(sa.text(
                f"CREATE DATABASE {quote(name)} TEMPLATE {quote(template)} STRATEGY = FILE_COPY"
            )))
            try:
                await asyncio.shield(creation)
            except asyncio.CancelledError:
                await creation
                created = True
                raise
            created = True
        yield _sibling(source_url, name)
    finally:
        try:
            if created:
                cleanup = asyncio.create_task(drop())
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise
        except Exception as exc:
            if name.startswith("nora_e6_trial_"):
                raise RuntimeError("eval trial database cleanup failed") from exc
            logging.getLogger(__name__).warning("eval sandbox drop failed (%s)", type(exc).__name__)
        finally:
            await admin.dispose()


def _collapse_duplicate_proactive_notes(
    reminders: Sequence[Reminder],
) -> tuple[Reminder, ...]:
    """Resolve duplicate open proactive notes before seeding to satisfy uniqueness."""
    def note_id(reminder: Reminder) -> str | None:
        if reminder.kind != "proactive":
            return None
        payload = reminder.payload or {}
        note_id_value = payload.get("note_id") if isinstance(payload, dict) else None
        return str(note_id_value) if note_id_value else None

    grouped: dict[str, list[Reminder]] = {}
    for reminder in reminders:
        nid = note_id(reminder)
        if nid is not None:
            grouped.setdefault(nid, []).append(reminder)

    # Match migration 0064 even though snapshots normalize to pending. Prefer pending over firing,
    # then earliest due time, creation time and ID.
    def sort_key(reminder: Reminder) -> tuple[bool, datetime, datetime, object]:
        return (
            reminder.state == ReminderState.FIRING, reminder.due_at,
            reminder.created_at, reminder.id,
        )

    # Filter in input order so unrelated reminders and rows without note IDs keep their positions.
    winners = {nid: min(rows, key=sort_key) for nid, rows in grouped.items()}
    return tuple(
        reminder for reminder in reminders
        if note_id(reminder) is None or reminder is winners[note_id(reminder)]  # type: ignore[index]
    )


def as_knowledge(shot: Snapshot) -> Knowledge:
    """Reconstruct without database access. Preserve timestamps and derive standing age from the cut
    so seeding at that instant restores the original update time."""
    return Knowledge(
        # Never copy source accounts. Known people use loaded roster IDs for name projection. Others
        # and Nora use minted IDs.
        transcript=tuple(
            Message(
                # `messages.body` is nullable; `NormalizedMessage.body` is not.
                # An empty body is a row the renderer drops, which is what a
                # bodiless row already does in production.
                body=row.body or "",
                name=row.sender_name,
                # None preserves an unknown sender. An empty string would request the name's
                # default.
                person=row.person_id,
                # Translate historical citations to assigned sandbox IDs through the original label.
                label=row.id,
                at_ms=row.ts,
                is_nora=row.is_nora,
            )
            for row in shot.transcript
        ),
        standing=None if shot.standing is None else shot.standing.body,
        standing_age_hours=(
            None if shot.standing is None
            else (shot.before_ms - shot.standing.updated_at) / _HOUR_MS
        ),
        culture=None if shot.culture is None else shot.culture.body,
        # THE CHARACTER BLOCKS: the unit's account and each listed person's,
        # each with the age it had, so `<unit_culture>` and `<character>`
        # render as the recorded turn rendered them.
        unit_culture=(
            None if shot.unit_culture is None
            else _account_seed(shot.unit_culture, before_ms=shot.before_ms)
        ),
        nora_account=(
            None if shot.nora_account is None
            else _account_seed(shot.nora_account, before_ms=shot.before_ms)
        ),
        characters={
            person_id: _account_seed(account, before_ms=shot.before_ms)
            for person_id, account in shot.characters
        },
        # `<lessons>` as the unit held them at the instant (L5).
        lessons=shot.lessons,
        notes=tuple(_note_seed(note, revision) for note, revision in shot.notes),
        # Measure offsets at the cut to preserve exact overdue seconds. Collapse duplicate open
        # proactive notes first because history can violate current uniqueness.
        reminders=tuple(
            _reminder_seed(r, before_ms=shot.before_ms)
            for r in _collapse_duplicate_proactive_notes(shot.reminders)
        ),
    )


def _account_seed(account: CultureRevision, *, before_ms: int) -> AccountSeed:
    """One account as the seed that reproduces it, at the age it had."""
    return AccountSeed(
        body=account.body, age_hours=(before_ms - account.written_at) / _HOUR_MS,
    )


def _reminder_seed(reminder: Reminder, *, before_ms: int) -> ReminderSeed:
    """Seed only outstanding reminders, whose state, firing time and outcome are fixed."""
    instant = datetime.fromtimestamp(before_ms / 1000, tz=UTC)
    return ReminderSeed(
        text=reminder.text,
        due_in_seconds=(reminder.due_at - instant).total_seconds(),
        created_seconds_ago=(instant - reminder.created_at).total_seconds(),
        # Preserve the requester identity handle because proactive work uses it to attribute the
        # request.
        requester_person_id=reminder.requester_person_id,
        kind=reminder.kind,
        payload=reminder.payload,
    )


def _note_seed(note: Note, revision: NoteRevision) -> NoteSeed:
    """Keep the source note ID because reminder payloads still refer to it."""
    return NoteSeed(
        id=note.id,
        title=note.title,
        description=note.description,
        body=revision.body,
        uncertainty=note.uncertainty,
        closing_condition=note.closing_condition,
        # Carry both anchor forms so notes with only entity IDs remain valid.
        anchor_date=note.anchor_date,
        anchor_entity_ids=tuple(note.anchor_entity_ids),
    )


@dataclass(frozen=True, slots=True)
class Sandboxed:
    """What `sandbox_from_snapshot` left behind, for the drive that follows."""

    #: The instant the room stands at — the case's `before_ms`, which is also
    #: the subject's frozen clock. The input line, if any, arrives here.
    now_ms: int
    #: Historical row id -> the id the sandbox's store assigned the copy.
    rows: dict[int | str, int]
    # Preserve one rendered message per row, oldest first, including speaker attribution. Bare
    # bodies would give the judge no evidence linking words to people.
    transcript: tuple[str, ...]


#: Where one `<message>` element ends and the next begins in `render_transcript`'s
#: output. Only there: a body is `escape`d, so a `<` inside one is `&lt;` and a
#: body's own newlines can never be followed by `<message `.
_NEXT_MESSAGE = re.compile(r"\n(?=<message )")


def judge_source(
    rows: Sequence[TranscriptRow],
    *,
    persons: Persons,
    platform: str,
    display_name: str,
    now: datetime,
) -> tuple[str, ...]:
    """Render sandbox rows because source IDs can yield different names. Use the self flag for
    Nora's configured name and profile then unknown for unmapped speakers. Never expose account
    IDs to judges. Refuse split rows to prevent shifted attribution."""
    named = persons.name_transcript(rows, platform=platform)
    rendered = render_transcript(named, display_name=display_name, now=now, stable=True)
    elements = tuple(_NEXT_MESSAGE.split(rendered)) if rendered else ()
    if len(elements) != len(rows):
        raise ValueError(
            f"the rendered window split into {len(elements)} messages for "
            f"{len(rows)} rows; a judge's source must be one element per row"
        )
    return elements


async def sandbox_from_snapshot(
    subject: Subject,
    *,
    source_url: str,
    before_ms: int,
    revocation_authority_url: str | None = None,
    leave_room_for_arrival: bool = True,
) -> Sandboxed:
    """Use policy-derived keys and a frozen clock to preserve ages. Reject self-copy and empty
    windows because wrong room IDs or cuts can look empty. Real timestamps make the reserved
    arrival step informational."""
    if make_url(source_url).database == make_url(subject.database_url).database:
        raise ValueError(
            "source_url names the subject's own database "
            f"({make_url(source_url).database!r}); the sandbox is seeded FROM "
            "the deployment's clone INTO a database of its own, never from "
            "itself"
        )
    clock_ms = int(subject.deps.clock().timestamp() * 1000)
    if clock_ms != before_ms:
        raise ValueError(
            f"the subject's clock reads {clock_ms} and the moment is "
            f"{before_ms}; compose it with SubjectSpec.now at the moment, or "
            "every age the model sees is measured against the wrong instant"
        )
    authority = require_revocation_authority(revocation_authority_url)
    platform, conversation_id = subject.room
    revocations = await require_renumberable_cut(authority, subject.unit)
    engine = create_readonly_sql_engine(source_url)
    try:
        shot = await snapshot(
            engine,
            platform=platform,
            conversation_id=conversation_id,
            culture_key=subject.culture_key,
            unit=subject.unit,
            before_ms=before_ms,
            # The persons the room LISTS, which is exactly whose accounts
            # `<character>` renders in it (`Persons.room_members`).
            person_ids=[
                ref.person_id for ref in
                subject.deps.persons.room_members(subject.listed_persons)
            ],
        )
        await _copy_rosters(engine, subject.database_url, subject.deps.clock())
    finally:
        await engine.dispose()
    if not shot.transcript:
        raise ValueError(
            f"the source holds no row for {platform}/{conversation_id} at or "
            f"before {before_ms}; a moment before the room's first line is "
            "not a moment, and an unknown id reads exactly the same"
        )
    await bind_renumbered_cut(authority, subject.database_url, revocations)
    written = await know(
        subject, as_knowledge(shot), now_ms=before_ms,
        leave_room_for_arrival=leave_room_for_arrival,
    )
    # Read the seeded rows and join their media as the turn does, so the
    # judge grades against the same evidence. Label the judge's own read.
    join: MediaJoin = subject.deps.media_join
    shown = await join.enrich(
        await subject.deps.audit.recent(
            conversation_id=conversation_id, limit=len(shot.transcript),
        ),
        path="judge_source",
    )
    return Sandboxed(
        now_ms=written.now_ms,
        rows=written.rows,
        transcript=judge_source(
            shown,
            persons=subject.deps.persons,
            platform=platform,
            display_name=subject.cfg.doctrine.display_name,
            now=subject.deps.clock(),
        ),
    )


async def _copy_rosters(source: AsyncEngine, target_url: str, at: datetime) -> None:
    """Every room's recorded rosters at or before `at`: the members the subject reads."""
    target = create_sql_engine(target_url)
    try:
        async with source.connect() as src, target.begin() as dst:
            rows = (await src.execute(
                sa.select(*(c for c in ROOM_ROSTER.c if c.name != "id"))
                .where(ROOM_ROSTER.c.recorded_at <= at).order_by(ROOM_ROSTER.c.id)
            )).mappings().all()
            if rows:
                await dst.execute(sa.insert(ROOM_ROSTER), [dict(row) for row in rows])
    finally:
        await target.dispose()


async def restored_room(
    subject: Subject,
    *,
    source_url: str,
    before_ms: int,
    revocation_authority_url: str | None = None,
) -> Sandboxed:
    """Verify the nonempty source IDs exactly after full restore without rewriting rows. Reject
    self-copy and clock drift. Join restored media through the turn's store so judges see
    readings alongside messages."""
    if make_url(source_url).database == make_url(subject.database_url).database:
        raise ValueError(
            "source_url names the subject's own database "
            f"({make_url(source_url).database!r}); a full restore is read FROM the "
            "deployment's clone INTO a database of its own, never from itself"
        )
    clock_ms = int(subject.deps.clock().timestamp() * 1000)
    if clock_ms != before_ms:
        raise ValueError(
            f"the subject's clock reads {clock_ms} and the moment is "
            f"{before_ms}; compose it with SubjectSpec.now at the moment, or "
            "every age the model sees is measured against the wrong instant"
        )
    authority = require_revocation_authority(revocation_authority_url)
    platform, conversation_id = subject.room
    at = datetime.fromtimestamp(before_ms / 1000, tz=UTC)

    source = create_readonly_sql_engine(source_url)
    try:
        async with source.connect() as conn:
            held = await history.message_ids_as_of(conn, platform, conversation_id, at)
    finally:
        await source.dispose()
    target = create_async_engine(subject.database_url)
    try:
        async with target.connect() as conn:
            restored = {int(i) for i in (await conn.execute(
                sa.select(MESSAGES.c.id).where(
                    MESSAGES.c.platform == platform,
                    MESSAGES.c.conversation_id == conversation_id,
                )
            )).scalars()}
    finally:
        await target.dispose()
    if not held:
        raise ValueError(
            f"the source held no row for {platform}/{conversation_id} at "
            f"{at.isoformat()}; a moment before the room's first line is not a "
            "moment, and an unknown id reads exactly the same"
        )
    if restored != held:
        raise ValueError(
            f"the restore holds {len(restored)} rows for the room and the source "
            f"held {len(held)} at the instant ({len(restored - held)} extra, "
            f"{len(held - restored)} missing); a full restore copies ids "
            "verbatim, so the row map is the identity only when the two agree"
        )
    await verify_restored_cut(authority, subject.database_url, acquisition="restored_room")
    join: MediaJoin = subject.deps.media_join
    shown = await join.enrich(
        await subject.deps.audit.recent(conversation_id=conversation_id, limit=len(held)),
        path="judge_source",
    )
    return Sandboxed(
        now_ms=before_ms,
        rows={i: i for i in sorted(held)},
        transcript=judge_source(
            shown,
            persons=subject.deps.persons,
            platform=platform,
            display_name=subject.cfg.doctrine.display_name,
            now=subject.deps.clock(),
        ),
    )




async def seed_documents(subject: Subject, case_name: str, specs: Sequence[dict[str, Any]]) -> None:
    """Seed checked one-paragraph documents at revision one because the source has none. Refuse
    disabled documents so missing tools cannot look like model failure."""
    if not specs:
        return
    if not subject.cfg.documents.enabled:
        raise ValueError(
            f"case {case_name!r} seeds documents, but the subject's config has "
            "[documents] off, so neither the block nor the tools exist; run it on a "
            "subject whose config has them on (`--deployment-config`)"
        )
    platform, conversation_id = subject.room
    for spec in specs:
        page = {
            "version": 1,
            "root": {
                "type": "Page",
                "props": {"title": spec["title"]},
                "children": [{"type": "Markdown", "props": {"text": spec["body"]}}],
            },
        }
        checked = check_document(page)
        if not checked.ok or checked.document is None:
            raise ValueError(f"case {case_name!r}: document {spec['title']!r} does not check")
        await subject.deps.documents.create(
            document_id=uuid.UUID(spec["id"]),
            platform=platform,
            conversation_id=conversation_id,
            created_by="eval",
            revision=RevisionIn(
                title=checked.title, spec=checked.document, text=checked.text,
                sha256=checked.sha256, media=(), written_by="eval",
            ),
        )
