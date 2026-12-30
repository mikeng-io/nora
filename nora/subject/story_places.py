"""Where the people of a story are, as their phones would tell it: positions with a little noise,
taken up by Nora's own collector and folded into stays and trips by her own analytics."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.analytics.composition import AnalyticsDependencies, build_rollup
from nora.domain.presence import WireState
from nora.infra.life360 import CircleRead, Member, PlacesRead, ReadStatus
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.schema_presence import PRESENCE_FIXES
from nora.infra.sql.schema_rollup import ROLLUP_BUILD
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.presence.collector import CircleSpec, PresenceCollector
from nora.subject.eval_evidence import EvidenceError
from nora.subject.story import Event, Story, given
from nora.subject.story_unit import circle_id, phone_id

_MINUTE = 60_000
#: The collector looks each minute while somebody is on the way, and each ten when nobody is.
#: A healthy collector leaves no gap over fifteen, and Nora calls a stay one after ten.
MOVING_MS, STILL_MS = _MINUTE, 10 * _MINUTE
#: After somebody comes or goes: two looks that show it, and the one that makes it a stay.
_AFTER_CHANGE_MS = (0, _MINUTE, 2 * _MINUTE, 10 * _MINUTE)
#: When her analytics run after a change; it is told by then what the looks above saw.
_FOLD_AFTER_MS = (2 * _MINUTE, 10 * _MINUTE)
_NOISE_M = 12.0
_METRES_PER_DEGREE = 111_320.0
_DRIVING_KMH = 20.0


def _ms(event: Event) -> tuple[int, int]:
    return int(event.at.timestamp() * 1000), int(given(event.until).timestamp() * 1000)


def _noise(event: Event, at_ms: int) -> tuple[float, float]:
    """Metres north and east of the true position; the same for the same event and minute."""
    drawn = hashlib.sha256(f"{event.id}\x1f{at_ms}".encode()).digest()
    angle = 2 * math.pi * int.from_bytes(drawn[:4]) / 2**32
    distance = _NOISE_M * int.from_bytes(drawn[4:8]) / 2**32
    return distance * math.cos(angle), distance * math.sin(angle)


def _metres(first: tuple[float, float], second: tuple[float, float]) -> float:
    north = (second[0] - first[0]) * _METRES_PER_DEGREE
    east = (second[1] - first[1]) * _METRES_PER_DEGREE * math.cos(math.radians(first[0]))
    return math.hypot(north, east)


class Phones:
    """What Life360 would answer at a time of the story. It stands in for its client only."""

    auth_failures = 0

    def __init__(self, story: Story) -> None:
        self._people = [person.key for person in story.sharing]
        self._spans: dict[tuple[str, bool], list[Event]] = {}
        for event in story.spans:
            self._spans.setdefault((event.who, event.kind == "offline"), []).append(event)

    def _during(self, person: str, offline: bool, at_ms: int) -> Event | None:
        spans = self._spans.get((person, offline), [])
        index = bisect_right(spans, at_ms, key=lambda event: _ms(event)[0]) - 1
        return spans[index] if index >= 0 and at_ms < _ms(spans[index])[1] else None

    def member(self, person: str, at_ms: int) -> Member:
        if self._during(person, True, at_ms) is not None:
            return Member(phone_id(person), WireState.DISCONNECTED)
        event = self._during(person, False, at_ms)
        if event is None:  # The story does not say; neither does the phone.
            return Member(phone_id(person), WireState.NO_FIX)
        began, ended = _ms(event)
        points = [(place.lat, place.lng) for place in event.places]
        there, speed = points[0], 0.0
        if event.kind == "way":
            part = (at_ms - began) / (ended - began)
            there = tuple(a + (b - a) * part for a, b in zip(*points, strict=True))
            speed = _metres(points[0], points[1]) / (ended - began) * 3600
        north, east = _noise(event, at_ms)
        stay = event.places[0] if event.kind == "stay" else None
        return Member(
            phone_id(person), WireState.LIVE, ts_ms=at_ms,
            lat=there[0] + north / _METRES_PER_DEGREE,
            lng=there[1] + east / (_METRES_PER_DEGREE * math.cos(math.radians(there[0]))),
            accuracy_m=15.0, is_driving=speed > _DRIVING_KMH, speed_kmh=round(speed, 1),
            address=f"{stay.name}, {stay.district}" if stay else None,
            arrived_ms=began if stay else None)

    async def read_circle(self, *, circle_id: str, now_ms: int) -> CircleRead:
        return CircleRead(ReadStatus.OK, self.members(now_ms))

    def members(self, at_ms: int) -> tuple[Member, ...]:
        return tuple(self.member(person, at_ms) for person in self._people)

    async def read_places(self, *, circle_id: str, now_ms: int) -> PlacesRead:
        """Nobody in a story has saved a place in the app."""
        return PlacesRead(ReadStatus.OK, ())


@dataclass(frozen=True)
class Looks:
    """When the collector looks, and after which of its looks the analytics run."""

    at_ms: tuple[int, ...]
    folds_ms: tuple[int, ...]

    @classmethod
    def of(cls, story: Story) -> Looks:
        spans = [(event, *_ms(event)) for event in story.spans]
        if not spans:
            return cls((), ())
        first = min(began for _, began, _ in spans)
        last = min(max(ended for *_, ended in spans), int(story.ends.timestamp() * 1000))
        changes = {at for _, began, ended in spans for at in (began, ended)}
        # While the story says nothing of anybody, the phones have nothing to say either.
        looks = {at for at in range(first, last + 1, STILL_MS)
                 if any(began <= at <= ended for _, began, ended in spans)}
        looks |= {at + after for at in changes for after in _AFTER_CHANGE_MS}
        for event, began, ended in spans:
            if event.kind == "way":
                looks |= {*range(began, ended, MOVING_MS)}
        folds = {at + after for at in changes for after in _FOLD_AFTER_MS}
        return cls(tuple(sorted(at for at in looks if first <= at <= last)),
                   tuple(sorted(at for at in folds if first <= at <= last)))

    def between(self, times: Sequence[int], after_ms: int, until_ms: int) -> Sequence[int]:
        return times[bisect_right(times, after_ms):bisect_right(times, until_ms)]


class Whereabouts:
    """Nora's collector and analytics over the phones of a story, each run by the player."""

    def __init__(self, story: Story, cfg: Any, engine: AsyncEngine, registration: Any) -> None:
        circle = circle_id(story)
        self._circle = CircleSpec(circle, {phone_id(p.key): p.key for p in story.sharing})
        self._phones, self._looks = Phones(story), Looks.of(story)
        self._engine = engine
        self._collector = PresenceCollector(
            client=self._phones,  # type: ignore[arg-type]  # the client's two reads
            store=PresenceStore(engine, registration=registration,
                                aggregate_graph=SqlCognitiveGraph(engine)),
            circles=(self._circle,), cadence_seconds=MOVING_MS / 1000,
            health_log=SqlSourceHealthLog(engine, registration=registration))
        self._analytics: AnalyticsDependencies = build_rollup(cfg, engine=engine)

    async def look(self, at_ms: int) -> None:
        read = await self._collector.collect_once(self._circle, now_ms=at_ms)
        if read.status is not ReadStatus.OK:
            raise EvidenceError("story: the collector did not keep a position")

    async def fold(self) -> int:
        """One tick of the analytics process, and the time it folded up to; a person it could not
        fold stops the story."""
        runner = self._analytics.runner
        if runner is None or (through_ms := await runner.projection_time()) is None:
            raise EvidenceError("story: the analytics have nothing to fold")
        build_id = await runner.ensure_build(through_ms=through_ms)
        report = await runner.run(build_id=build_id, through_ms=through_ms)
        if report.failed:
            raise EvidenceError("story: the analytics could not fold everybody")
        return through_ms

    async def require_kept(self, since_ms: int, until_ms: int, folds: Mapping[int, int]) -> None:
        """Every position the phones told before `until_ms` stands in the database, with who was
        reachable and who was not. `folds`: by when it was due, how far each fold of the part got;
        none is missing, and what is kept reaches as far as the last."""
        at_ms = self._looks.between(self._looks.at_ms, -1, until_ms - 1)
        told = [(member.life360_id, look, member) for look in at_ms
                for member in self._phones.members(look)]
        who = self._circle.members
        fixes = {(who[phone], look, member.lat, member.lng)
                 for phone, look, member in told if member.has_fix}
        states, last = set(), dict[str, str]()
        for phone, look, member in told:
            if last.get(phone) != member.wire_state.value:
                last[phone] = member.wire_state.value
                states.add((who[phone], look, last[phone]))
        due = self._looks.between(self._looks.folds_ms, since_ms - 1, until_ms - 1)
        f, m, b = PRESENCE_FIXES.c, PRESENCE_MEMBER_STATE.c, ROLLUP_BUILD.c
        async with self._engine.connect() as conn:
            kept = {tuple(row) for row in await conn.execute(
                sa.select(f.person_id, f.ts, f.lat, f.lng))}
            known = {tuple(row) for row in await conn.execute(
                sa.select(m.person_id, m.at_ms, m.state))}
            folded = await conn.scalar(sa.select(b.through_ms).where(b.status == "current"))
        if kept != fixes or known != states:
            raise EvidenceError("story: the positions on record are not those the phones told")
        if tuple(folds) != tuple(due) or (due and (folded is None or folded < folds[due[-1]])):
            raise EvidenceError("story: the positions were not folded")
