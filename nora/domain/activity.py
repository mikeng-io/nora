"""Digital observations and the continuous-to-discrete boundary."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

Visibility = Literal["observed", "private_hidden", "unavailable", "not_linked"]
Availability = Literal[
    "online",
    "away",
    "idle",
    "looking_to_play",
    "looking_to_trade",
    "snooze",
    "busy",
    "dnd",
    "offline",
    "unknown",
]
Kind = Literal["playing", "listening", "streaming", "voice", "custom"]
Event = Literal["session_began", "session_ended", "milestone"]
POLL_SECONDS = 30
MAX_GAP_MS = 90_000
SETTLE_MS = 60_000
MIN_DURATION_SECONDS = 600
COALESCE_GAP_SECONDS = 300
MILESTONES_PER_HOUR = 8
MAX_TITLE_CHARS = 120


def _clean_title(text: str) -> str:
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in text)
    return " ".join(cleaned.split())[:MAX_TITLE_CHARS].rstrip()


@dataclass(frozen=True, slots=True)
class Activity:
    kind: Kind
    title: str
    # Distinguish channels with identical display names. Never rendered.
    key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", _clean_title(self.title))

    @property
    def canonical(self) -> str:
        if self.kind == "listening":
            return "listening"
        return self.key or " ".join(self.title.casefold().split())


@dataclass(frozen=True, slots=True)
class Milestone:
    """Only adapters with immutable native ids can emit these."""

    kind: str
    native_event_id: str
    title: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", _clean_title(self.title))


@dataclass(frozen=True, slots=True)
class ActivityObservation:
    source: str
    account_id: str
    observed_at: datetime
    visibility: Visibility
    availability: Availability = "unknown"
    activities: tuple[Activity, ...] = ()
    milestones: tuple[Milestone, ...] = ()

    def __post_init__(self) -> None:
        if not self.source or not self.account_id or self.observed_at.utcoffset() is None:
            raise ValueError("Observation requires source, account and aware time")


class ActivitySource(Protocol):
    """A poll yields once per requested account. A stream may continue yielding."""

    @property
    def source(self) -> str: ...

    def observations(self, accounts: frozenset[str]) -> AsyncIterator[ActivityObservation]: ...


@dataclass(slots=True)
class Session:
    kind: Kind
    title: str
    key: str
    start: int
    last: int
    settled: bool = False
    missing: int | None = None
    partial: bool = False
    continuous_since: int | None = None
    longest_ms: int = 0


def fold(
    sessions: list[Session],
    activities: tuple[Activity, ...],
    now: int,
    coalesce_gap_seconds: int = COALESCE_GAP_SECONDS,
) -> list[tuple[Event, Session]]:
    """Advance only on positive observations. A failed read cannot end a session."""
    changes: list[tuple[Event, Session]] = []
    current = {(a.kind, a.canonical): a for a in activities if a.kind != "custom"}
    for session in sessions.copy():
        key = session.kind, session.key
        if session.missing is not None and now - session.missing >= coalesce_gap_seconds * 1000:
            if session.settled:
                changes.append(("session_ended", session))
            sessions.remove(session)
        elif key not in current:
            if not session.settled:
                sessions.remove(session)
            elif session.missing is None:
                session.missing = now
        else:
            current.pop(key)
            if not session.settled and now - session.last > MAX_GAP_MS:
                session.start = now
            if session.missing is not None or now - session.last > MAX_GAP_MS:
                session.continuous_since = now
            since = session.start if session.continuous_since is None else session.continuous_since
            session.longest_ms = max(session.longest_ms, now - since)
            session.last, session.missing = now, None
            if not session.settled and now - session.start >= SETTLE_MS:
                session.settled = True
                changes.append(("session_began", session))
    for (kind, canonical), activity in current.items():
        title = "Listening" if kind == "listening" else activity.title
        sessions.append(Session(kind, title, canonical, now, now))
    return changes
