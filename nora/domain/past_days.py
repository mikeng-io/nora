"""What a past day on the map is read from: the audience recorded for that time, and the
computed stays and trips with what each location circle saw of them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from nora.domain.presence import PresenceFix, WireState

RoomKey = tuple[str, str]
Interval = tuple[int, int]
#: From here on a time without a position is told as one. A shorter one is not: that a mark is
#: missing would hint at a short pause of sharing, which nobody else could have noticed.
QUIET_MS = 1_800_000


@dataclass(frozen=True, slots=True)
class RecordedRoom:
    """One room as recorded: its unit while location was enabled there, else None, and its
    members' platform ids, None when its roster was not recorded or could not be read."""

    unit: str | None
    members: frozenset[str] | None


@dataclass(frozen=True, slots=True)
class AudienceSpan:
    """The recorded audience over `[from_ms, to_ms)`, in which no record changed. `circles` is
    who shared each circle, and a room's value is None, where that part has no usable record."""

    from_ms: int
    to_ms: int
    circles: Mapping[str, frozenset[str]] | None
    rooms: Mapping[RoomKey, RecordedRoom | None]


class RecordedAudiences(Protocol):
    async def __call__(
        self, rooms: Sequence[RoomKey], from_ms: int, to_ms: int,
    ) -> tuple[AudienceSpan, ...]:
        """The recorded audience of `rooms` over the whole interval, in time order."""
        ...


@dataclass(frozen=True, slots=True)
class EpisodeTarget:
    """One person's episodes in one unit's copy, as one circle's own positions saw them."""

    person_id: str
    subject_ids: tuple[str, ...]
    circle_id: str
    unit: str


@dataclass(frozen=True, slots=True)
class Readings:
    """What the collector recorded over an interval, by person, circle and unit."""

    #: Each change of sharing with its time, from the one in force at the beginning.
    states: Mapping[tuple[str, str], tuple[tuple[int, WireState], ...]]
    #: While the circle was read with no longer gap than a healthy source leaves.
    polled: Mapping[str, tuple[Interval, ...]]
    #: While the circle received the person's positions. A quiet between two of them parts it
    #: only where another circle received one inside: that somebody was elsewhere is not told.
    seen: Mapping[tuple[str, str, str], tuple[Interval, ...]]
    #: From one position the circle received to the very next, where that took `QUIET_MS` or more.
    quiet: Mapping[tuple[str, str, str], tuple[Interval, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EpisodeRow:
    """A computed stay or trip as one target reaches it. `seen_from` and `seen_to` bound the
    circle's own positions inside it, None when it has none. `held`: its inputs changed and it
    waits for a rebuild."""

    person_id: str
    circle_id: str
    unit: str
    started_ms: int
    ended_ms: int
    seen_from: int | None
    seen_to: int | None
    held: bool


@dataclass(frozen=True, slots=True)
class StayRow(EpisodeRow):
    """The place it is linked to, as this circle knows it: `saved_id` and `saved_name` where the
    circle saved it, `street` where no circle did, and none of them where only another did."""

    lat: float
    lng: float
    radius_m: float
    home: bool = False
    saved_id: str | None = None
    saved_name: str | None = None
    street: str | None = None
    ongoing: bool = False


@dataclass(frozen=True, slots=True)
class TripRow(EpisodeRow):
    id: str


@dataclass(frozen=True, slots=True)
class TripTime:
    """One trip to read the line of, through one target."""

    trip_id: str
    target: EpisodeTarget
    from_ms: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class Episodes:
    """The stays and trips of one window. `reached` is how far each person's days are computed."""

    stays: tuple[StayRow, ...]
    trips: tuple[TripRow, ...]
    reached: Mapping[str, int]


class PastDayStore(Protocol):
    async def episodes(
        self, targets: Sequence[EpisodeTarget], from_ms: int, to_ms: int, *, trips: bool = True,
    ) -> Episodes:
        """Every stay of `targets` that overlaps the window, and every trip unless not asked."""
        ...

    async def readings(
        self, targets: Sequence[EpisodeTarget], from_ms: int, to_ms: int, *, now_ms: int,
        poll_gap_ms: int, seen_from: Mapping[str, int] | None = None,
    ) -> Readings:
        """What was recorded of the targets' people and circles over the interval. With
        `seen_from`, `seen` is read of the people it names, each from their own time."""
        ...

    async def trip(self, trip_id: str) -> tuple[str, int, int] | None:
        """Whose trip it is, and when it began and ended; it admits nobody by itself."""
        ...

    async def lines(self, trips: Sequence[TripTime]) -> dict[str, tuple[PresenceFix, ...]]:
        """Per trip, the admitted positions its circles saw from its first to its last, oldest
        first."""
        ...
