"""Seed case inputs through production stores in the subject's own Postgres database. Injecting
fakes would measure a different graph. Expose no store to the eval layer."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import nora.memory as memory
from nora.domain.media import MediaBlob
from nora.domain.models import NormalizedMessage
from nora.domain.rollup import room_key
from nora.infra.sql import create_sql_engine
from nora.infra.sql.lessons import SqlLessonStore

from .obtain import Subject

_HOUR_MS = 3_600_000
# The default identity maps this sender to a person, so its lines resolve as a real member's do.
# Any other name gets an unmapped sender: an unknown member, with person_name=None.
_KNOWN_SENDER = "+852111"
_KNOWN_PERSON = "miles_novak"
_KNOWN_NAME = "Miles"


@dataclass(frozen=True, slots=True)
class Message:
    """Keep case citations and times independent of insertion order. Platform names differ from
    resolved person IDs, so an unknown member can have a display name without a person."""

    body: str
    # None preserves a sealed sender's absent display name. A placeholder invents a name the room
    # never saw.
    name: str | None = _KNOWN_NAME
    #: Who this speaker resolves to. `None` means the identity does not know
    #: them; `""` means "use the default for this name".
    person: str | None = ""
    # Translate case labels to assigned row IDs. Forcing numbering could reject valid corpora or
    # check citations against unrelated rows.
    label: int | str | None = None
    #: When it was said. `None` spaces the window a minute apart ending one
    #: minute before `now_ms`, which is the default every corpus but this one
    #: relies on.
    at_ms: int | None = None

    # Use a real MediaBlob so production serialization and joins retain otherwise empty sticker
    # rows. A body and ID comparison alone cannot verify attachment presence.
    media: bool = False

    # Only the self flag marks her speech. A member named Nora is still a member.
    is_nora: bool = False


@dataclass(frozen=True, slots=True)
class NoteSeed:
    """None delegates IDs to the store for authored seeds. Preserve snapshot IDs because copied
    reminder payloads and title lookups still reference them."""

    title: str
    description: str
    body: str
    uncertainty: str = "open"
    closing_condition: str = "the room settles it"
    anchor_date: int | None = 20260901
    id: str | None = None
    #: The note's entity anchor (`Note.anchor_entity_ids`). A note from a real
    #: snapshot may carry this and no `anchor_date`; without it such a note
    #: could not be seeded at all.
    anchor_entity_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReminderSeed:
    """Seed only outstanding reminders so state and outcome need no overrides. Relative seconds
    avoid stale dates and preserve exact offsets from snapshots."""

    text: str
    # Seconds from now_ms. Negative values represent overdue rows for proactive firing.
    due_in_seconds: float
    #: Seconds from `now_ms` back to `created_at`. How long the room has been
    #: waiting on it, which is part of what a turn reads.
    created_seconds_ago: float = 0.0
    requester_person_id: str = _KNOWN_PERSON
    # Distinguish requested reminders from rows fired by proactive acts.
    kind: str = "reminder"
    payload: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class Written:
    """Stamp incoming messages with now_ms. Translate corpus labels through rows because database
    numbering is independent."""

    now_ms: int
    rows: dict[int | str, int]


@dataclass(frozen=True, slots=True)
class RoomSeed:
    """Seed standing per workspace room so an empty workspace cannot falsely satisfy expected
    silence. Exactly one operator-designated home receives workspace rows. Reject multiple homes."""

    conversation_id: str
    platform: str = "signal"
    label: str = ""
    home: bool = False
    transcript: tuple[Message, ...] = ()
    standing: str | None = None
    #: How long ago the standing was written. It renders as an AGE, and how
    #: stale a position is can be part of what a case judges.
    standing_age_hours: float | None = None


@dataclass(frozen=True, slots=True)
class AccountSeed:
    """Preserve revision age because both character and unit culture display it to the model."""

    body: str
    age_hours: float = 0.0


@dataclass(frozen=True, slots=True)
class Knowledge:
    """Everything a case says she knows. Empty is legal and is the knowledge
    cut — the `-unknown` twin of a pair is this class with one field dropped,
    which is why every field defaults."""

    transcript: tuple[Message, ...] = ()
    standing: str | None = None

    #: How long ago the standing was written; it renders as an AGE.
    standing_age_hours: float | None = None

    #: OTHER rooms of the same workspace, each with its own transcript and
    #: standing. Empty for every single-room case, which is most of them.
    rooms: tuple[RoomSeed, ...] = ()

    # Corpus-defined seconds between messages, oldest first, ending one step before now_ms.
    # Displayed ages affect whether the room has moved on.
    spacing_seconds: int = 60
    notes: tuple[NoteSeed, ...] = field(default_factory=tuple)

    #: Outstanding snapshot reminders, seeded as scheduled intentions in the subject's room.
    reminders: tuple[ReminderSeed, ...] = field(default_factory=tuple)

    #: A room Culture fixture, keyed by the resolved room's primary id.
    #: The seed stores one revision and its head together.
    culture: str | None = None

    #: The UNIT's own account (`unit_culture_key`), what `<unit_culture>`
    #: renders in every room of the unit. Written for the subject's room only.
    unit_culture: AccountSeed | None = None

    #: Her own account in the subject's unit (`nora_character_key`), what
    #: `<self>` renders.
    nora_account: AccountSeed | None = None

    #: Her active lessons in the subject's unit, oldest first, what `<lessons>`
    #: renders under `[lessons] render`. Seeded as
    #: lessons written at the instant: the block renders no age.
    lessons: tuple[str, ...] = ()

    # Copy only listed people's unit accounts because character renders no other keys.
    characters: Mapping[str, AccountSeed] = field(default_factory=dict)


def _speakers(
    transcript: tuple[Message, ...]
) -> dict[str | None, tuple[str, str | None]]:
    """Never copy source accounts. Mint stable IDs and substitute roster IDs for known people."""
    out: dict[str | None, tuple[str, str | None]] = {}
    for msg in transcript:
        if msg.name in out:
            continue
        if msg.name == _KNOWN_NAME:
            out[msg.name] = (_KNOWN_SENDER, _KNOWN_PERSON)
        else:
            out[msg.name] = (f"+8529{len(out):03d}", None)
    return out


def _sender_for(subject: Subject, platform: str, person: str) -> str:
    """Fail explicitly on missing roster IDs because ingest silently refuses unmapped senders."""
    ids = subject.deps.persons.platform_ids(platform, person)
    if not ids:
        raise ValueError(
            f"person {person!r} has no {platform} id in the subject's "
            "roster; ingest would refuse the line and nothing would raise"
        )
    return sorted(ids)[0]


async def arrive(
    subject: Subject,
    body: str,
    *,
    room: tuple[str, str] | None = None,
    now_ms: int,
    name: str = _KNOWN_NAME,
    person: str | None = None,
    media_blobs: tuple[MediaBlob, ...] = (),
) -> int:
    """Append a fresh untagged roster message for ambient paths that bypass ingest. Keep arrival
    separate from history so callers need no direct store access."""
    platform, conversation_id = room or subject.room
    person_id: str | None
    if person is not None:
        sender_id, person_id = _sender_for(subject, platform, person), person
    elif name == _KNOWN_NAME:
        sender_id, person_id = _KNOWN_SENDER, _KNOWN_PERSON
    else:
        sender_id, person_id = "+8529900", None
    return await subject.deps.audit.append(
        message=NormalizedMessage(
            platform=platform,
            conversation_id=conversation_id,
            conversation_type="group",
            sender_id=sender_id,
            sender_name=name,
            timestamp=now_ms,
            body=body,
            raw={},
            media_blobs=media_blobs,
        ),
        person_id=person_id,
    )


async def deliver(
    subject: Subject,
    body: str,
    *,
    room: tuple[str, str] | None = None,
    now_ms: int,
    name: str = _KNOWN_NAME,
    person: str | None = None,
    mention: bool = False,
) -> None:
    """Dispatch without preinsertion because ingest audits once. None selects the known synthetic
    sender. Reject unmapped senders and empty mention targets so failed admission cannot resemble
    silence. Signal engagement uses structural mentions or replies when text triggers are off."""
    platform, conversation_id = room or subject.room
    if person is not None:
        sender_id = _sender_for(subject, platform, person)
    else:
        sender_id = _KNOWN_SENDER if name == _KNOWN_NAME else "+8529900"
    mentions: frozenset[str] = frozenset()
    if mention:
        mentions = frozenset(subject.deps.registry.self_aliases())
        if not mentions:
            raise ValueError(
                "the case states a mention of her, and the registry answers "
                "to no id on any enabled platform — the mention would engage "
                "nothing and the case would read as silence"
            )
    await subject.deps.dispatcher.on_message(
        NormalizedMessage(
            platform=platform,
            conversation_id=conversation_id,
            conversation_type="group",
            sender_id=sender_id,
            sender_name=name,
            timestamp=now_ms,
            body=body,
            raw={},
            mentions=mentions,
        )
    )


class Spawned:
    """Track only this subject's new tasks and descendants by wrapping its background instance.
    Restore spawn on close so other subjects and application code are unaffected."""

    def __init__(self, subject: Subject) -> None:
        self._background = subject.deps.background
        self.tasks: list[asyncio.Task[None]] = []
        spawn = self._background.spawn

        def recording(coro: Any) -> asyncio.Task[None]:
            task = spawn(coro)
            self.tasks.append(task)
            return task

        self._background.spawn = recording  # type: ignore[method-assign]

    def close(self) -> None:
        with contextlib.suppress(AttributeError):
            del self._background.spawn


def watch(subject: Subject) -> Spawned:
    """`settle()`'s argument, built BEFORE the line that starts the turn."""
    return Spawned(subject)


async def settle(
    subject: Subject, *, spawned: Spawned, timeout_seconds: float = 180.0,
) -> bool:
    """Dispatch returns early to keep listeners responsive. Wait on new tasks and descendants only,
    returning false on timeout. Counts can fall to baseline mid-turn as prior tasks finish,
    masking unfinished calls as silence."""
    try:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while not all(t.done() for t in list(spawned.tasks)):
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.05)
        return True
    finally:
        spawned.close()


def silent_failures(subject: Subject) -> float:
    """Compare total silent failures before and after dispatch because background errors resemble
    deliberate silence. Sum across labels so newly added reasons count without a second registry."""
    return sum(
        v for key, v in subject.deps.metrics.snapshot().items()
        if key and key[0] == "nora_silent_failures_total"
    )


async def heard(
    subject: Subject,
    *,
    room: tuple[str, str] | None = None,
    after_id: int = 0,
    limit: int = 200,
) -> tuple[tuple[str, str], ...]:
    """Return own audit bodies and delivery states since the anchor. Records precede sends, so wire
    failures and pending delivery must stay distinct from silence."""
    _, conversation_id = room or subject.room
    rows = await subject.deps.audit.recent(
        conversation_id=conversation_id, limit=limit,
    )
    return tuple(
        (r.body or "", r.delivery_status.value)
        for r in rows
        if r.is_nora and r.id > after_id
    )


async def last_row_id(
    subject: Subject, *, room: tuple[str, str] | None = None,
) -> int:
    """The newest row id in the room, so `heard` can be asked for what came
    AFTER a turn rather than for everything she has ever said."""
    _, conversation_id = room or subject.room
    rows = await subject.deps.audit.recent(conversation_id=conversation_id, limit=1)
    return rows[-1].id if rows else 0


async def know(
    subject: Subject,
    knowledge: Knowledge,
    *,
    room: tuple[str, str] | None = None,
    now_ms: int | None = None,
    leave_room_for_arrival: bool = True,
) -> Written:
    """Stamp arrivals with the returned recent time to sort after the window and keep rendered ages
    stable. Without an arrival end at now_ms so a fresh final line never appears one step older."""
    if now_ms is None:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
    platform, conversation_id = room or subject.room
    rows: dict[int | str, int] = {}

    speakers = _speakers(knowledge.transcript)
    step = knowledge.spacing_seconds * 1000
    reserved = step if leave_room_for_arrival else 0
    base = now_ms - reserved - (len(knowledge.transcript) - 1) * step
    for i, msg in enumerate(knowledge.transcript):
        sender_id, person_id = speakers[msg.name]
        if msg.person != "":
            person_id = msg.person
        # Production projects names by platform account, not person_id.
        # Use the loaded roster; never copy source account ids into a fixture.
        ids = (subject.deps.persons.platform_ids(
                   platform, subject.deps.persons.subject_id_for(person_id))
               if not msg.is_nora and person_id else frozenset())
        if ids:
            sender_id = sorted(ids)[0]
        else:
            # A synthetic account must not accidentally name a roster person.
            while subject.deps.persons.resolve(platform, sender_id) is not None:
                sender_id += "0"
        row_id = await subject.deps.audit.append(
            message=NormalizedMessage(
                platform=platform,
                conversation_id=conversation_id,
                conversation_type="group",
                sender_id=sender_id,
                sender_name=msg.name,
                timestamp=msg.at_ms if msg.at_ms is not None else base + i * step,
                body=msg.body,
                raw={},
                media_blobs=(
                    (
                        MediaBlob(
                            # Room and index already identify the row without interpolating its
                            # body.
                            sha256=hashlib.sha256(
                                f'{conversation_id}:{i}'.encode()
                            ).hexdigest(),
                            media_type="image/jpeg",
                            size=1024,
                        ),
                    )
                    if msg.media
                    else ()
                ),
            ),
            person_id=person_id,
            is_nora=msg.is_nora,
        )
        if msg.label is not None:
            rows[msg.label] = row_id

    # The OTHER rooms of this workspace, each written into its own room.
    for extra in knowledge.rooms:
        extra_room = (extra.platform, extra.conversation_id)
        if extra.transcript:
            await know(
                subject,
                Knowledge(
                    transcript=extra.transcript,
                    spacing_seconds=knowledge.spacing_seconds,
                ),
                room=extra_room,
                now_ms=now_ms,
                leave_room_for_arrival=leave_room_for_arrival,
            )
    # Use another engine on the same database because composition keeps its own engine private.
    engine = create_sql_engine(subject.database_url)
    try:
        if knowledge.reminders:
            base = datetime.fromtimestamp(now_ms / 1000, tz=UTC)
            async with engine.begin() as conn:
                for seed in knowledge.reminders:
                    await memory.wire.seed_scheduled_intention(
                        conn, unit=subject.unit, room=room_key(platform, conversation_id),
                        requester=seed.requester_person_id, text=seed.text,
                        created_at=base - timedelta(seconds=seed.created_seconds_ago),
                        due_at=base + timedelta(seconds=seed.due_in_seconds),
                    )
        if room is None and knowledge.lessons:
            lesson_store = SqlLessonStore(engine)
            # STAGGERED by a millisecond each, oldest first: the block is
            # ordered by `created_at`, and a shared one falls back to a
            # random UUID, so the order would change draw to draw.
            for i, body in enumerate(knowledge.lessons):
                await lesson_store.create(
                    unit=subject.unit, body=body, citations=("case-seed",),
                    written_at=now_ms - (len(knowledge.lessons) - i),
                    established_by="case-seed",
                )
    finally:
        await engine.dispose()
    return Written(now_ms=now_ms, rows=rows)
