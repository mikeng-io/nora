"""Read use case for `presence` `activity`: what the people of a unit do online, now or in a window
of the past, as far as a person's own clearance lets them be told."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from nora.domain.api import Page, Read, ReadOutcome, Scope, ScopeKind
from nora.domain.lineage import PLAY
from nora.domain.managed_ports import BindingStore
from nora.domain.values import now_utc

log = logging.getLogger("nora.people.activity_reads")

_SOURCE = "presence.activity"
_ORDER = "person,source"


class WhoseOpen(Protocol):
    async def __call__(self, kind: str, person: str, unit: str) -> frozenset[str]:
        """Whose own things of `kind` the person's own pages may tell in `unit`, asked anew at
        every call. Raises when a list of people could not be read."""
        ...


class ActivityReadings(Protocol):
    """What is recorded of people online, told by the ids that `people` are given."""

    async def live(
        self, unit: str, people: Mapping[str, str], now: datetime,
    ) -> list[dict[str, Any]]: ...

    async def page_timeline(
        self, unit: str, viewer: str, people: Mapping[str, str], now: datetime,
        start: datetime, end: datetime,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ShownActivity:
    """One thing somebody does or did. A time is None where it isn't told."""

    kind: str
    title: str | None
    since: datetime | None = None
    until: datetime | None = None
    last_confirmed_at: datetime | None = None
    end_confirmed: bool | None = None
    coverage: str | None = None


@dataclass(frozen=True)
class PersonActivity:
    """What one source tells of one person."""

    person_id: str
    name: str | None
    source: str
    activities: tuple[ShownActivity, ...]
    availability: str | None = None
    observed_at: datetime | None = None


class _UnreadError(Exception):
    """Nothing could be told of anybody asked about; becomes the `unavailable` answer."""


_Told = tuple[list[PersonActivity], bool]


def _last_seen_before(shown: ShownActivity, since: datetime) -> bool:
    """Whether nobody saw it go on in the window: telling it would give away who hides since."""
    return (shown.coverage not in (None, "covered") and shown.last_confirmed_at is not None
            and shown.last_confirmed_at < since)


class ActivityReads:
    """What somebody hides, what could not be read and an account that is not linked are one and
    the same here: that person is left out and the page is not complete."""

    def __init__(
        self, *, readings: ActivityReadings | None, bindings: BindingStore, whose: WhoseOpen,
        screen: Callable[[str], str | None], clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._readings, self._bindings, self._whose = readings, bindings, whose
        self._screen, self.clock = screen, clock

    async def list_now(
        self, viewer: str, *, unit: str, person: str | None = None, kind: str | None = None,
    ) -> Read[Page[PersonActivity]]:
        """What people do at this moment."""
        async def read(names: Mapping[str, str | None], at: datetime) -> _Told:
            rows = await self._recorded.live(unit, {one: one for one in names}, at)
            seen = [row for row in rows if row["visibility"] == "observed"]
            if not seen:
                raise _UnreadError
            items = [PersonActivity(
                row["person"], names[row["person"]], row["source"],
                tuple(ShownActivity(one["kind"], self._words(one["title"]))
                      for one in row["activities"] if kind in (None, one["kind"])),
                row["availability"], datetime.fromisoformat(row["observed_at"])) for row in seen]
            return ([item for item in items if kind is None or item.activities],
                    len(seen) == len(rows) and {row["person"] for row in rows} == names.keys())

        return await self._answer(viewer, unit, person, read)

    async def list_past(
        self, viewer: str, *, unit: str, since: datetime, until: datetime,
        person: str | None = None, kind: str | None = None,
    ) -> Read[Page[PersonActivity]]:
        """What people did between `since` and `until`, which is not after now."""
        async def read(names: Mapping[str, str | None], at: datetime) -> _Told:
            told = await self._recorded.page_timeline(
                unit, viewer, {one: one for one in names}, at, since, until)
            coverage = told.get("coverage", ())
            watched = [(part["person"], part["source"]) for part in coverage
                       if part["coverage"] == "covered"]
            # Its status is of everybody together; whoever was watched is told of all the same.
            if told["status"] == "unavailable" and not watched:
                raise _UnreadError
            held: dict[tuple[str, str], list[ShownActivity]] = {
                one: [] for one in watched if kind is None}
            for entry in told["timeline"]:
                shown = self._entry(entry)
                if _last_seen_before(shown, since):
                    continue
                if kind in (None, shown.kind):
                    held.setdefault((entry["person"], entry["source"]), []).append(shown)
            return ([PersonActivity(one, names[one], source, tuple(done))
                     for (one, source), done in held.items()],
                    len(watched) == len(coverage)
                    and {part["person"] for part in coverage} == names.keys())

        return await self._answer(viewer, unit, person, read)

    @property
    def _recorded(self) -> ActivityReadings:
        if self._readings is None:
            raise _UnreadError
        return self._readings

    def _words(self, title: str) -> str | None:
        return None if self._screen(title) else title

    def _entry(self, entry: Mapping[str, Any]) -> ShownActivity:
        since, title = datetime.fromisoformat(entry["start"]), self._words(entry["title"])
        if entry["event"] == "milestone":
            return ShownActivity("milestone", title, since)
        end = entry["end"]
        return ShownActivity(
            entry["kind"], title, since, None if end is None else datetime.fromisoformat(end),
            datetime.fromisoformat(entry["last_confirmed_at"]), entry["end_confirmed"],
            entry["coverage"])

    async def _open(self, viewer: str, unit: str, person: str | None) -> frozenset[str]:
        found = await self._whose(PLAY, viewer, unit)
        return found if person is None else found & {person}

    async def _answer(
        self, viewer: str, unit: str, person: str | None,
        read: Callable[[Mapping[str, str | None], datetime], Awaitable[_Told]],
    ) -> Read[Page[PersonActivity]]:
        """Ask who is open, read of them alone, and ask again before anything is released."""
        now = self.clock()
        try:
            standings = await self._bindings.standings_of(await self._open(viewer, unit, person))
            names = {one: standing.person.display_name or None
                     for one, standing in standings.items() if standing.usable}
            if not names:  # Whoever is out of sight reads as nobody, before any source is asked.
                return self._read(ReadOutcome.NOTHING_FOUND, None, now)
            items, whole = await read(names, now)
            still = await self._open(viewer, unit, person)
            if not still & names.keys():
                return self._read(ReadOutcome.NOTHING_FOUND, None, now)
            return self._read(ReadOutcome.OK, Page(
                items=tuple(sorted((item for item in items if item.person_id in still),
                                   key=lambda item: (item.person_id, item.source))),
                order=_ORDER, complete=whole), now)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log an id or a title
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return self._read(ReadOutcome.UNAVAILABLE, None, now)

    @staticmethod
    def _read(
        outcome: ReadOutcome, page: Page[PersonActivity] | None, now: datetime,
    ) -> Read[Page[PersonActivity]]:
        failed = outcome is ReadOutcome.UNAVAILABLE
        return Read(outcome=outcome, payload=page, observed_at=now, source=_SOURCE,
                    scope=Scope(kind=ScopeKind.SELF), failed_sources=(_SOURCE,) if failed else (),
                    complete=not failed)
