"""Fold presence evidence in recorded order and resume from the last fix consumed. Advance
time only on recorded evidence because silence can mean collection failure.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from nora.domain.mobility import RawFix, Stay, TaggedPlace

#: Hong Kong: the unit's local day and ISO week.
LOCAL_TZ = "Asia/Hong_Kong"

#: Before every event, whatever its time (a synthetic Record may start before the epoch).
NEVER = -(2**62)

#: The offset a cited interval is printed in: Hong Kong's, fixed.
_CITED_TZ = timezone(timedelta(hours=8), "HKT")


class EventPosition(NamedTuple):
    """Order fixes consistently at the watermark so splitting reads across runs cannot alter
    the fold.
    """

    recorded_ms: int
    id: int


def start_position() -> EventPosition:
    """Where a fold that has read nothing stands: before every event."""
    return EventPosition(NEVER, 0)


@dataclass(frozen=True)
class FixEvent:
    position: EventPosition
    fix: RawFix


@dataclass(frozen=True)
class FoldState:
    """Resume one person's build with its open stay. A fix older than the newest one folded
    is only counted, because finished stays must not change.
    """

    position: EventPosition = field(default_factory=start_position)
    logical_now_ms: int = NEVER
    #: The time of the newest fix folded.
    frontier_ts: int = NEVER
    window_ids: tuple[int, ...] = ()
    tags_sha256: str | None = None
    open_stay: Stay | None = None
    late_fixes: int = 0


class NoRollupBuildError(RuntimeError):
    """No current build means unavailable because uncomputed results cannot establish absence."""


@dataclass(frozen=True)
class StoredCorridor:
    """One `presence_corridors` row of a build: a named route and its trip totals."""

    id: int
    subject_id: str
    sequence: tuple[str, ...]
    sample_count: int
    first_seen_ts: int
    last_seen_ts: int


def stay_to_json(stay: Stay | None) -> dict[str, Any] | None:
    if stay is None:
        return None
    return {
        "subject_id": stay.subject_id, "person_id": stay.person_id,
        "circle_id": stay.circle_id, "started_ts": stay.started_ts,
        "ended_ts": stay.ended_ts, "lat": stay.lat, "lng": stay.lng,
        "radius_m": stay.radius_m, "fix_count": stay.fix_count,
        "address": stay.address,
    }


def stay_from_json(data: Mapping[str, Any] | None) -> Stay | None:
    if not data:
        return None
    return Stay(
        subject_id=data["subject_id"], person_id=data["person_id"],
        circle_id=data["circle_id"], started_ts=int(data["started_ts"]),
        ended_ts=int(data["ended_ts"]), lat=float(data["lat"]),
        lng=float(data["lng"]), radius_m=float(data["radius_m"]),
        fix_count=int(data["fix_count"]), address=data.get("address"),
    )


def tags_sha256(tags: Iterable[TaggedPlace]) -> str:
    """Stable digest of saved places so plan inputs trigger recomputation when changed."""
    ordered = sorted(
        (t.circle_id, t.place_id, t.name, t.lat, t.lng, t.radius_m) for t in tags
    )
    return hashlib.sha256(json.dumps(ordered).encode()).hexdigest()


class LineageEntry(NamedTuple):
    """One `(kind, subject, origin room)` a row rests on. `message` carries its room as `origin`
    (`platform:conversation_id`); `presence` names the placed person.
    """

    kind: str
    subject: str | None
    origin: str | None


def presence_lineage(*persons: str) -> tuple[LineageEntry, ...]:
    """Placing a person is presence, whatever row does it."""
    return tuple(LineageEntry("presence", p, None) for p in sorted(set(persons)))


def message_lineage(*rooms: str) -> tuple[LineageEntry, ...]:
    return tuple(LineageEntry("message", None, r) for r in sorted(set(rooms)))


def lineage_json(entries: Iterable[LineageEntry]) -> list[list[str | None]]:
    """The stored form: a sorted, de-duplicated JSON array of triples."""
    return [list(e) for e in sorted(set(entries), key=lambda e: tuple(x or "" for x in e))]


def room_key(platform: str, conversation_id: str) -> str:
    return f"{platform}:{conversation_id}"


def local_date(ts_ms: int, tz_name: str = LOCAL_TZ) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=ZoneInfo(tz_name)).date().isoformat()


def local_day_bounds(day: str, tz_name: str = LOCAL_TZ) -> tuple[int, int]:
    """`[start, end)` of a local date, epoch ms."""
    tz = ZoneInfo(tz_name)
    d = date.fromisoformat(day)
    start = datetime(d.year, d.month, d.day, tzinfo=tz)
    end = start + timedelta(days=1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def days_touched(start_ms: int, end_ms: int, tz_name: str = LOCAL_TZ) -> list[str]:
    """Every local date an interval touches, oldest first."""
    first = date.fromisoformat(local_date(start_ms, tz_name))
    last = date.fromisoformat(local_date(max(start_ms, end_ms), tz_name))
    out: list[str] = []
    d = first
    while d <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def iso_week(ts_ms: int, tz_name: str = LOCAL_TZ) -> str:
    y, w, _ = datetime.fromtimestamp(ts_ms / 1000, tz=ZoneInfo(tz_name)).isocalendar()
    return f"{y}-W{w:02d}"


def iso_week_bounds(week: str, tz_name: str = LOCAL_TZ) -> tuple[int, int]:
    year, w = week.split("-W")
    monday = date.fromisocalendar(int(year), int(w), 1)
    tz = ZoneInfo(tz_name)
    start = datetime(monday.year, monday.month, monday.day, tzinfo=tz)
    return int(start.timestamp() * 1000), int((start + timedelta(days=7)).timestamp() * 1000)


def overlap_ms(a0: int, a1: int, b0: int, b1: int) -> int:
    return max(0, min(a1, b1) - max(a0, b0))


def utc_ms(value: datetime) -> int:
    return int(value.astimezone(UTC).timestamp() * 1000)


@dataclass(frozen=True)
class Citation:
    """Cite kind, subject and interval because rebuilds can change row ids and exact boundaries."""

    kind: str
    subject: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class Resolution:
    """A citation resolved against one build: overlapping row ids, or `unsupported` when empty."""

    citation: Citation
    row_ids: tuple[int, ...]

    @property
    def unsupported(self) -> bool:
        return not self.row_ids


def resolve_by_overlap(
    citation: Citation, rows: Sequence[tuple[int, int, int]],
) -> Resolution:
    """Match overlapping intervals and treat a zero-length citation as an instant contained by
    the row.
    """
    hits = [
        rid for rid, start, end in rows
        if (start <= citation.end_ms and end >= citation.start_ms)
    ]
    return Resolution(citation=citation, row_ids=tuple(sorted(hits)))


def iso(ts_ms: int) -> str:
    """Render citation times to seconds in Hong Kong time because epoch milliseconds are hard
    for a model to interpret.
    """
    return datetime.fromtimestamp(ts_ms / 1000, tz=_CITED_TZ).isoformat(timespec="seconds")


def episode_key(subject: str, start_ms: int, end_ms: int) -> str:
    """Key by subject and interval so equivalent rebuilt episodes retain their identity."""
    return f"{subject}|{iso(start_ms)}/{iso(end_ms)}"


@dataclass(frozen=True)
class HealthRow:
    """One `source_health` row as the proof reads it."""

    source: str
    scope: str
    event: str
    outcome: str
    at_ms: int
    detail: str = ""
