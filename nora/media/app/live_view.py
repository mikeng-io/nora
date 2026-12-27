"""Who the camera of a live call shows (docs/design/voice/live-call.md «Who is in the picture»):
each picture is compared once with the unit's own references, consent is asked anew for each, and a
name needs a sure answer in several pictures. The caller may say that a face is theirs, which holds
for this one call. Nothing is learned or kept: what was measured of a face goes with its picture,
and what the caller said was theirs with the call."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median_low
from time import monotonic
from typing import Any

from nora.media.domain.face_decision import decide
from nora.media.domain.face_references import as_reference
from nora.media.domain.faces import Face, MatcherSettings, Reference
from nora.media.domain.recognition import References

log = logging.getLogger("nora.media.live_view")

#: Of the last pictures that were looked at, a name must be sure in so many.
LOOKED, HOLDS = 4, 2
#: How long one picture may take, from asking who may be named to the last comparison.
LOOK_SECONDS = 6.0
#: How long the caller's own face is sought once they say it is there, which is less than their page
#: waits, and how many views of it are kept while the call lasts, the newest.
CLAIM_SECONDS, OWN_FACES = 5.0, 4

Told = Callable[[str, list[str], int, bool], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _Seen:
    """Who is surely in one picture, how many others are, and who might be named at that time."""

    sure: frozenset[str]
    others: int
    nameable: frozenset[str]
    #: The caller, while they may say that a face is theirs: whoever said no may not either.
    caller: str | None = None


class LiveView:
    """One call's camera. Only the newest picture waits; the talk never waits for any."""

    def __init__(
        self, *, unit: str, caller: str, finder: Any, references: References,
        name_of: Callable[[str], Awaitable[str | None]], look_seconds: float = LOOK_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._unit, self._caller = unit, caller
        self._finder, self._references = finder, references
        self._name_of, self._look_seconds = name_of, look_seconds
        self._newest: bytes | None = None
        self._came = asyncio.Event()
        self._last: list[_Seen | None] = []
        self._told: object = None
        self._times_off = 0
        self._own: list[Face] = []
        self._clock, self._claimed_until = clock, 0.0

    def see(self, picture: bytes) -> None:
        self._newest = picture
        self._came.set()

    def off(self) -> None:
        """The camera went off, so who was there is past."""
        self._newest = None
        self._claimed_until = 0.0
        self._times_off += 1
        self._came.set()

    def claim(self) -> None:
        """The caller says that the one face in view that nobody is known by is theirs."""
        self._claimed_until = self._clock() + CLAIM_SECONDS

    async def run(self, told: Told) -> None:
        while True:
            await self._came.wait()
            self._came.clear()
            picture, self._newest = self._newest, None
            if picture is None:
                self._last.clear()
                self._told = None
                continue
            before = self._times_off
            seen = await self._look(picture)
            if before != self._times_off:  # what the picture showed is past
                self._last.clear()
                self._told = None
                continue
            self._last = [*self._last, seen][-LOOKED:]
            if (now := self._now()) is None or now == self._told:
                continue
            status, people, others, may_be_you = now
            names = [name for person in people if (name := await self._name_of(person))]
            if before != self._times_off:
                continue
            others += len(people) - len(names)
            await told(status, names, others, may_be_you and others == 1)
            self._told = now

    def _now(self) -> tuple[str, tuple[str, ...], int, bool] | None:
        """What the last pictures say together, None while they do not say it yet."""
        seen = [one for one in self._last if one is not None]
        if not seen:
            return ("unavailable", (), 0, False) if len(self._last) > 1 else None
        if len(seen) < HOLDS:
            return None
        # A no counts from the next picture on, whoever was sure before it.
        here = tuple(sorted(
            person for person in seen[-1].nameable
            if sum(person in one.sure for one in seen) >= HOLDS))
        heads = median_low([len(one.sure) + one.others for one in seen[-3:]])
        others = max(0, heads - len(here))
        return "ok", here, others, (
            others == 1 and seen[-1].caller is not None and seen[-1].caller not in here)

    async def _look(self, picture: bytes) -> _Seen | None:
        try:
            async with asyncio.timeout(self._look_seconds):
                return await self._compare(picture)
        except Exception as exc:  # noqa: BLE001 — never a traceback that could name anybody
            log.warning("a picture of a call was not looked at: %s", type(exc).__name__)
            return None

    async def _compare(self, picture: bytes) -> _Seen | None:
        found = await self._finder.find_faces(picture)
        if found.status == "unavailable":
            return None
        held = await self._references.held(self._unit)
        standing = await self._references.standings(
            self._unit, {self._caller, *(stored.person_id for stored in held)})
        against = [as_reference(stored, who.ids[0], refused=who.refused) for stored in held
                   if (who := standing[stored.person_id]).standing == "nameable"]
        # Asked also where no face is found, which is often only one that was missed.
        nameable = frozenset(one.person for one in against)
        own = standing[self._caller]
        caller = own.ids[0] if own.standing == "nameable" else None
        if any(who.standing == "unreadable" for who in standing.values()):
            caller = None  # the face could be theirs, and nobody can tell
        if caller is not None and self._own:
            nameable |= {caller}
        if not found.faces:
            return _Seen(frozenset(), 0, nameable, caller)
        against = [one for one in against if one.face.matcher == found.fingerprint]
        now = datetime.now(UTC)
        faces = [Face(
            vector=face.vector, matcher=found.fingerprint, picture="camera", index=index,
            occasion="camera", at=now, poster="camera", alone=len(found.faces) == 1,
            size_px=face.size, detector_score=face.score, sharpness=face.sharpness,
        ) for index, face in enumerate(found.faces)]
        settings = MatcherSettings(matcher=found.fingerprint)
        answers = decide(faces, against, settings)
        sure = frozenset(a.person for a in answers if a.verdict == "sure" and a.person)
        if caller is not None and caller not in sure:
            # What the caller says of their face takes no other's name, a possible one included.
            free = {key for a in answers if a.verdict == "unknown" or a.person == caller
                    for key in a.faces}
            if self._is_theirs([face for face in faces if face.key in free], settings):
                sure, nameable = sure | {caller}, nameable | {caller}
        if caller in sure:
            self._claimed_until = 0.0  # what was said of their face is answered
        return _Seen(sure, len(faces) - len(sure), nameable, caller)

    def _is_theirs(self, free: list[Face], settings: MatcherSettings) -> bool:
        """Whether one of the faces nobody else may have is, or is now said to be, the caller's."""
        own = [Reference(self._caller, face) for face in self._own
               if face.matcher == settings.matcher]
        if any(answer.verdict == "sure" for answer in decide(free, own, settings)):
            return True
        if len(free) != 1 or self._clock() >= self._claimed_until:
            return False
        self._claimed_until, self._own = 0.0, [*self._own, *free][-OWN_FACES:]
        return True
