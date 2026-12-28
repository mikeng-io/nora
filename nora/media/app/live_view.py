"""Who the camera of a live call shows (docs/design/voice/live-call.md «Who is in the picture»):
each picture is compared once with the unit's own references, consent is asked anew for each, and a
name belongs to a face that is followed. The caller may say that a face is theirs, for this one
call. What was measured of a face goes when it is no longer followed: nothing is learned or kept."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from nora.domain.faces import FaceResult, FoundFace
from nora.domain.in_view import (
    Box,
    FaceInPicture,
    PersonInView,
    PictureLookedAt,
    WhoIsInView,
)
from nora.media.domain.face_decision import decide
from nora.media.domain.face_references import as_reference
from nora.media.domain.faces import Face, MatcherSettings, Reference
from nora.media.domain.following import HOLDS, LOOKED, Followed, Following, Look
from nora.media.domain.recognition import References

log = logging.getLogger("nora.media.live_view")

#: How long one picture may take, from asking who may be named to the last comparison.
LOOK_SECONDS = 6.0
#: How long the caller's own face is sought once they say it is there, which is less than their page
#: waits, and how many views of it are kept while the call lasts, the newest.
CLAIM_SECONDS, OWN_FACES = 5.0, 4
#: What a face can be compared by: how far it is turned at most, 0 facing and 0.5 in profile, and
#: how large and how sharp it is at least.
CLEAR_TURN, CLEAR_SIZE, CLEAR_SHARPNESS = 0.25, 40, 20.0

#: After so long without a look anybody may have come, so nobody is followed across it.
STALE_SECONDS = 5.0

Told = Callable[[WhoIsInView], Awaitable[None]]
LookedAt = Callable[[PictureLookedAt], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _Seen:
    """What one picture gave: its faces as they are followed, and what they were compared with."""

    found: FaceResult
    followed: tuple[Followed, ...] = ()
    against: tuple[Reference, ...] = ()
    #: The caller, while they may say that a face is theirs: whoever said no may not either.
    caller: str | None = None
    #: What everybody followed by name is called.
    names: Mapping[str, str] = field(default_factory=dict)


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
        self._newest: tuple[int, bytes] | None = None
        self._came = asyncio.Event()
        self._following = Following()
        self._looked = self._missed = 0
        self._looked_at = clock()
        #: What was told last, who was there by name when that was known last, by what they are
        #: called, and who was named in this call and has left since.
        self._told: object = None
        self._present: dict[str, str] = {}
        self._went: set[str] = set()
        self._waited = False
        self._times_off = 0
        self._own: list[Face] = []
        self._clock, self._claimed_until = clock, 0.0

    def see(self, picture: bytes, number: int = 0) -> None:
        self._newest = number, picture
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

    async def run(self, told: Told, looked: LookedAt) -> None:
        while True:
            await self._came.wait()
            self._came.clear()
            newest, self._newest = self._newest, None
            if newest is None:
                self._forget()
                continue
            before, began = self._times_off, self._clock()
            seen = await self._look(newest[1])
            if before != self._times_off:  # what the picture showed is past
                self._forget()
                continue
            if seen is None:
                self._missed += 1
            else:
                self._missed, self._looked = 0, self._looked + 1
                await looked(PictureLookedAt(
                    picture=newest[0], took_seconds=round(self._clock() - began, 3),
                    faces=tuple(_measured(seen, i) for i in range(len(seen.followed)))))
            await self._tell(told, seen)

    def _forget(self) -> None:
        self._following.end()
        self._looked = self._missed = 0
        self._went |= self._present.keys()
        self._told, self._present, self._waited = None, {}, False

    async def _names(self) -> dict[str, str]:
        """What everybody followed by name is called. Without one, nobody can be told who it is."""
        people = {face.person for face in self._following.faces if face.person is not None}
        return {person: name for person in sorted(people)
                if (name := await self._name_of(person))}

    async def _tell(self, told: Told, seen: _Seen | None) -> None:
        """Say who is there where that is known and has changed."""
        if seen is None:
            if self._missed < (LOOKED if self._looked else HOLDS) or self._told == "unavailable":
                return
            self._told = "unavailable"
            self._following.end()  # anybody may come and go while nobody looks
            await told(WhoIsInView(known=False))
            return
        if self._looked < HOLDS:
            return
        if self._following.shows_a_new_face() and not self._waited:
            self._waited = True  # the next picture says whether it is somebody
            return
        self._waited = False
        names = seen.names
        here = sorted(self._following.here(),
                      key=lambda face: face.look.box[0] + face.look.box[2] / 2)
        known = {face.person: face.number for face in here if face.person in names}
        others = len(here) - len(known)
        may_be_caller = others == 1 and seen.caller is not None and seen.caller not in known
        now = known, others, may_be_caller
        if now == self._told:
            return
        before = self._present
        gone = [person for person in self._following.left() if person in before]
        self._went.update(gone)
        left = tuple(before[person] for person in gone)
        people = tuple(PersonInView(
            face.number, names.get(face.person or ""),
            came_back=face.person in self._went) for face in here)
        self._told = now
        self._present = {person: names[person] for person in known if person is not None}
        self._went -= self._present.keys()
        await told(WhoIsInView(True, people, left, may_be_caller))

    async def _look(self, picture: bytes) -> _Seen | None:
        try:
            async with asyncio.timeout(self._look_seconds):
                seen = await self._compare(picture)
                return None if seen is None else replace(seen, names=await self._names())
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
        nameable = {one.person for one in against}
        own = standing[self._caller]
        caller = own.ids[0] if own.standing == "nameable" else None
        if any(who.standing == "unreadable" for who in standing.values()):
            caller = None  # the face could be theirs, and nobody can tell
        if caller is not None and self._own:
            nameable.add(caller)
        self._following.only(nameable)
        against = [one for one in against if one.face.matcher == found.fingerprint]
        if self._clock() - self._looked_at > STALE_SECONDS:
            self._following.end()
        self._looked_at = self._clock()
        looks = [_as_look(face, found) for face in found.faces]
        followed = self._following.follow(looks)
        if not found.faces:
            return _Seen(found, caller=caller)
        sure = self._who(found, followed, against, caller)
        if caller is not None:
            against += self._own_references(caller, found.fingerprint)
        self._following.name([(
            face, sure.get(index),
            _alike(looks[index].vector, face.person, against) if looks[index].clear else None,
        ) for index, face in enumerate(followed)])
        return _Seen(found, tuple(followed), tuple(against), caller)

    def _who(
        self, found: FaceResult, followed: Sequence[Followed], against: Sequence[Reference],
        caller: str | None,
    ) -> dict[int, str]:
        """Whom the faces of this picture surely show, by their place among them."""
        now = datetime.now(UTC)
        faces = [Face(
            vector=face.vector, matcher=found.fingerprint, picture="camera", index=index,
            occasion="camera", at=now, poster="camera", alone=len(found.faces) == 1,
            size_px=face.size, detector_score=face.score, sharpness=face.sharpness,
        ) for index, face in enumerate(found.faces)]
        settings = MatcherSettings(matcher=found.fingerprint)
        answers = decide(faces, against, settings)
        sure: dict[int, str] = {
            index: a.person for a in answers if a.verdict == "sure" and a.person
            for _, index in a.faces}
        if caller is not None and caller not in sure.values():
            # What the caller says of their face takes no other's name, a possible one included.
            free = [faces[index] for a in answers if a.verdict == "unknown" or a.person == caller
                    for _, index in a.faces if followed[index].person in (None, caller)]
            if (theirs := self._theirs(caller, free, settings)) is not None:
                sure[theirs.index] = caller
        if caller in sure.values():
            self._claimed_until = 0.0  # what was said of their face is answered
        return sure

    def _own_references(self, caller: str, matcher: str) -> list[Reference]:
        return [Reference(caller, face) for face in self._own if face.matcher == matcher]

    def _theirs(
        self, caller: str, free: list[Face], settings: MatcherSettings,
    ) -> Face | None:
        """The face nobody else may have that is, or is now said to be, the caller's."""
        for answer in decide(free, self._own_references(caller, settings.matcher), settings):
            if answer.verdict == "sure":
                return next(face for face in free if face.key == answer.faces[0])
        if len(free) != 1 or self._clock() >= self._claimed_until:
            return None
        self._claimed_until, self._own = 0.0, [*self._own, *free][-OWN_FACES:]
        return free[0]


def _as_look(face: FoundFace, found: FaceResult) -> Look:
    return Look(_share(face, found), face.vector, clear=(
        abs(face.turn) <= CLEAR_TURN and face.size >= CLEAR_SIZE
        and face.sharpness >= CLEAR_SHARPNESS))


def _share(face: FoundFace, found: FaceResult) -> Box:
    left, top, width, height = face.box
    return (left / found.width, top / found.height, width / found.width, height / found.height)


def _alike(
    vector: Sequence[float], person: str | None, against: Sequence[Reference],
) -> float | None:
    """How like a face is to the nearest picture of one person; None without any."""
    return max((math.sumprod(vector, one.face.vector) for one in against
                if one.person == person), default=None)


def _measured(seen: _Seen, index: int) -> FaceInPicture:
    """One face as its call's page may see it: a likeness only to whom it is named."""
    face, followed = seen.found.faces[index], seen.followed[index]
    name = seen.names.get(followed.person or "")
    return FaceInPicture(
        number=followed.number, name=name, box=followed.look.box, joined=followed.joined,
        pictures=followed.pictures, steady=followed.steady,
        likeness=None if name is None else _alike(face.vector, followed.person, seen.against),
        score=face.score, turn=face.turn,
        sharpness=face.sharpness, size=face.size)
