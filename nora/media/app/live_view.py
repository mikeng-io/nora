"""Who the camera of a live call shows (docs/design/voice/live-call.md «Who is in the picture»):
each picture is compared once with the unit's own references, consent is asked anew for each, and a
name needs a sure answer in several pictures. Nothing is learned or kept: what was measured of a
face goes with its picture."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median_low
from typing import Any

from nora.media.domain.face_decision import decide
from nora.media.domain.face_references import as_reference
from nora.media.domain.faces import Face, MatcherSettings
from nora.media.domain.recognition import References

log = logging.getLogger("nora.media.live_view")

#: Of the last pictures that were looked at, a name must be sure in so many.
LOOKED, HOLDS = 4, 2
#: How long one picture may take, from asking who may be named to the last comparison.
LOOK_SECONDS = 6.0

Told = Callable[[str, list[str], int], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _Seen:
    """Who is surely in one picture, how many others are, and who might be named at that time."""

    sure: frozenset[str]
    others: int
    nameable: frozenset[str]


class LiveView:
    """One call's camera. Only the newest picture waits; the talk never waits for any."""

    def __init__(
        self, *, unit: str, finder: Any, references: References,
        name_of: Callable[[str], Awaitable[str | None]], look_seconds: float = LOOK_SECONDS,
    ) -> None:
        self._unit, self._finder, self._references = unit, finder, references
        self._name_of, self._look_seconds = name_of, look_seconds
        self._newest: bytes | None = None
        self._came = asyncio.Event()
        self._last: list[_Seen | None] = []
        self._told: object = None
        self._times_off = 0

    def see(self, picture: bytes) -> None:
        self._newest = picture
        self._came.set()

    def off(self) -> None:
        """The camera went off, so who was there is past."""
        self._newest = None
        self._times_off += 1
        self._came.set()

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
            status, people, others = now
            names = [name for person in people if (name := await self._name_of(person))]
            if before != self._times_off:
                continue
            await told(status, names, others + len(people) - len(names))
            self._told = now

    def _now(self) -> tuple[str, tuple[str, ...], int] | None:
        """What the last pictures say together, None while they do not say it yet."""
        seen = [one for one in self._last if one is not None]
        if not seen:
            return ("unavailable", (), 0) if len(self._last) > 1 else None
        if len(seen) < HOLDS:
            return None
        # A no counts from the next picture on, whoever was sure before it.
        here = tuple(sorted(
            person for person in seen[-1].nameable
            if sum(person in one.sure for one in seen) >= HOLDS))
        heads = median_low([len(one.sure) + one.others for one in seen[-3:]])
        return "ok", here, max(0, heads - len(here))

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
        if not found.faces:
            return _Seen(frozenset(), 0, frozenset())
        held = [stored for stored in await self._references.held(self._unit)
                if stored.face.matcher == found.fingerprint]
        standing = await self._references.standings(
            self._unit, {stored.person_id for stored in held})
        against = [as_reference(stored, who.ids[0], refused=who.refused) for stored in held
                   if (who := standing[stored.person_id]).standing == "nameable"]
        now = datetime.now(UTC)
        faces = [Face(
            vector=face.vector, matcher=found.fingerprint, picture="camera", index=index,
            occasion="camera", at=now, poster="camera", alone=len(found.faces) == 1,
            size_px=face.size, detector_score=face.score, sharpness=face.sharpness,
        ) for index, face in enumerate(found.faces)]
        sure = frozenset(
            answer.person for answer in decide(faces, against, MatcherSettings(
                matcher=found.fingerprint)) if answer.verdict == "sure" and answer.person)
        return _Seen(sure, len(faces) - len(sure), frozenset(one.person for one in against))
