"""What happened, as one entry each in the audit log: a module declares the kind of a thing and says
when it happened, and the running process says once where entries go. Without such a place nothing
is kept. An entry never holds what somebody said, looked up or believes, and never a secret."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Literal, Protocol
from uuid import UUID

log = logging.getLogger("nora.audit_log")

Status = Literal["success", "failure", "unknown"]
Part = Literal["woke", "saw", "came", "size"]
Actor = Literal["nora", "service", "person"]
#: How many of what, by the part of the story it belongs to and its sort. What nobody counted is
#: absent, never zero.
Counts = Mapping[tuple[Part, str], int]

#: How every kind begins whose entries are the person's own, and told to nobody else.
OWN_SIGN_INS = "sign_in."
LANGUAGES = ("en", "zh-Hant-HK", "zh-Hans")
#: Why something ended as it did, in one word. A kind may declare more of its own.
REASONS = frozenset({
    "restart", "lost", "stopped", "timeout", "limit", "provider", "unavailable", "room_busy",
    "access_unread", "unfinished", "denied", "refused", "error", "unconfirmed", "silent",
})
_KIND = re.compile(r"[a-z_]+(\.[a-z_]+)+")
_WORD = re.compile(r"[a-z_]+")
#: A name that a release or a tool server declares. A sentence does not fit it.
_DECLARED_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,99}")
_ERROR_NAME = re.compile(r"[A-Za-z0-9_.]{1,120}")
_NOTHING: Counts = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class AuditKind:
    """One sort of thing that can happen, declared by the module that does it.

    `says` is the page's sentence in each language, `ocsf` the class and activity it is handed out
    as, `of` the type of what it is done to, and `why` the reasons it has beside the common ones."""

    name: str
    says: Mapping[str, str]
    ocsf: tuple[int, int]
    of: str | None = None
    why: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not _KIND.fullmatch(self.name):
            raise ValueError(f"an audit kind is called area.what_happened, not {self.name!r}")
        if set(self.says) != set(LANGUAGES) or not all(self.says.values()):
            raise ValueError(f"{self.name}: it needs a sentence in each of {', '.join(LANGUAGES)}")
        if bad := [word for word in (*self.why, *filter(None, [self.of]))
                   if not _WORD.fullmatch(word)]:
            raise ValueError(f"{self.name}: {', '.join(sorted(bad))} is no plain word")


@dataclass(frozen=True, slots=True)
class Place:
    """Where it happened, in the words the rest of Nora uses. Of a private room no entry leads
    anywhere: only what a model used there is kept."""

    unit: str | None = None
    #: The platform and its id of the room.
    room: tuple[str, str] | None = None
    private: bool = False


@dataclass(frozen=True, slots=True)
class Usage:
    """What a model call used. A count the provider did not tell is None."""

    job: str
    model: str
    served_model: str | None = None
    provider: str | None = None
    input_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class Ending:
    """How something ended. `shown` are ids of her memory that are counted by their sort."""

    status: Status = "success"
    reason: str | None = None
    error: str | None = None
    counts: Counts = _NOTHING
    shown: frozenset[str] = frozenset()
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    duration_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Entry:
    """One thing that happened, or that began and goes on while it has no `ending`."""

    id: UUID
    kind: AuditKind
    place: Place
    actor: Actor = "nora"
    cause: str | None = None
    parent: UUID | None = None
    #: What her memory knows a pass by.
    pass_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    #: The declared name of what it was done to: a tool, a setting, a service.
    target: str | None = None
    #: Or its id, of a thing of another area.
    object_id: UUID | None = None
    #: The client sign-in it was done through.
    through: str | None = None
    #: Who did it, where the actor is a person.
    person: str | None = None
    counts: Counts = _NOTHING
    usage: Usage | None = None
    ending: Ending | None = None


class Keeper(Protocol):
    """Takes entries at once, never waits and never raises."""

    def add(self, entry: Entry) -> None: ...

    def end(self, entry: Entry, ending: Ending) -> None: ...


_KEEPER: ContextVar[Keeper | None] = ContextVar("nora_audit_log_keeper", default=None)
_WITHIN: ContextVar[Happening | None] = ContextVar("nora_audit_log_within", default=None)


def keep_audit_log(keeper: Keeper) -> None:
    """Send every later entry of this context, and of the tasks it starts, to `keeper`."""
    _KEEPER.set(keeper)


def new_id(at: datetime | None = None) -> UUID:
    """A UUID of version 7 as PostgreSQL makes them: it begins with the time, first the
    milliseconds and then what is left of the moment in 12 bits, so ids are in the order of time."""
    whole, rest = divmod(time.time_ns() if at is None else int(at.timestamp() * 1e9), 1_000_000)
    random = int.from_bytes(os.urandom(8)) >> 2
    return UUID(int=whole << 80 | 7 << 76 | rest * 4096 // 1_000_000 << 64 | 2 << 62 | random)


def _error(name: str | None, status: Status) -> str | None:
    """The name of an error, never its message, which may quote anything."""
    return name if name and status != "success" and _ERROR_NAME.fullmatch(name) else None


class Happening:
    """Something that goes on. It ends once; a second ending is not heard."""

    def __init__(self, entry: Entry, keeper: Keeper) -> None:
        self.entry, self._keeper = entry, keeper
        self._started, self.ended = time.monotonic(), False

    def end(
        self, status: Status = "success", reason: str | None = None, *,
        error: BaseException | None = None, counts: Counts = _NOTHING,
        shown: frozenset[str] = frozenset(),
    ) -> None:
        if self.ended:
            return
        self.ended = True
        self._keeper.end(self.entry, Ending(
            status, _reason(self.entry.kind, reason),
            _error(type(error).__name__ if error is not None else None, status),
            counts, shown, duration_ms=round((time.monotonic() - self._started) * 1000)))


def begin(
    kind: AuditKind, place: Place, *, actor: Actor = "nora", cause: str | None = None,
    pass_id: str | None = None, target: str | None = None, counts: Counts = _NOTHING,
) -> Happening | None:
    """Something begins, which later things may be part of. None where nothing is kept of it."""
    keeper = _KEEPER.get()
    if keeper is None or place.private:
        return None
    entry = Entry(new_id(), kind, place, actor, cause, _parent(), pass_id,
                  target=declared(target), counts=counts)
    keeper.add(entry)
    return Happening(entry, keeper)


@contextmanager
def within(happening: Happening | None) -> Iterator[None]:
    """What happens in here is part of it."""
    token = _WITHIN.set(happening)
    try:
        yield
    finally:
        _WITHIN.reset(token)


def happened(
    kind: AuditKind, place: Place | None = None, *, status: Status = "success",
    reason: str | None = None, error: str | None = None, actor: Actor = "nora",
    target: str | None = None, counts: Counts = _NOTHING, usage: Usage | None = None,
    began: datetime | None = None, duration_ms: int | None = None,
    trace: tuple[str, str] | None = None, person: str | None = None,
    object_id: UUID | None = None, through: str | None = None,
) -> None:
    """Something happened and is over. It is part of what goes on around it, and in the same room
    unless `place` names another or another unit."""
    keeper, around = _KEEPER.get(), _WITHIN.get()
    if keeper is None:
        return
    where = place or Place()
    if around is not None and (place is None or where == Place(around.entry.place.unit)):
        where = around.entry.place
    trace_id, span_id = trace or (None, None)
    entry = Entry(
        new_id(began), kind, where, actor, parent=_parent(), trace_id=trace_id, span_id=span_id,
        target=declared(target), object_id=object_id, person=person, through=through,
        counts=counts, usage=usage)
    if where.private:
        if usage is None:
            return
        entry = replace(entry, parent=None, trace_id=None, span_id=None, target=None,
                        counts=_NOTHING, place=Place(private=True))
        reason = error = None
    ended = datetime.now(UTC) if began is None or duration_ms is None else (
        began + timedelta(milliseconds=duration_ms))
    keeper.add(replace(entry, ending=Ending(
        status, _reason(kind, reason),
        _error(error, status), at=ended, duration_ms=duration_ms)))


def declared(name: str | None) -> str | None:
    """`name` where it has the form of one that is declared, and no sentence."""
    return name if name and _DECLARED_NAME.fullmatch(name) else None


def _parent() -> UUID | None:
    around = _WITHIN.get()
    return around.entry.id if around is not None else None


def _reason(kind: AuditKind, reason: str | None) -> str | None:
    """A word that nobody declared is a fault of ours, and costs the word and not the entry."""
    if reason is None or reason in REASONS or reason in kind.why:
        return reason
    log.error("%s ended by a reason it does not declare", kind.name)
    return "error"
