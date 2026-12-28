"""The faces of a live call's camera, held together from one picture to the next
(docs/design/voice/live-call.md «Who is in the picture»). A name belongs to a followed face. It is
won by sure answers in several pictures, kept while the face is followed, and lost in any doubt."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from nora.domain.in_view import Box, Joined

#: Of a face's last pictures, a name must be sure in so many.
LOOKED, HOLDS = 4, 2
#: In so many pictures in a row without it, a face has left.
GONE = 3
#: Likeness of a face to what it was: enough by itself, or near where it was. In real clips a face
#: was, a second later, 0.85 to 0.93 like itself at the median, and over 0.62 nine times in ten.
SAME, ALIKE = 0.60, 0.40
#: How far a face moves between two pictures, and how near a new one takes its place, in faces.
NEAR, IN_PLACE = 1.5, 0.6
#: Two ways to go on that differ by less cannot be told apart: in likeness, and in nearness.
DOUBT_LIKE, DOUBT_NEAR = 0.05, 0.25


@dataclass(frozen=True, slots=True)
class Look:
    """One face of one picture. `clear`: it is not too turned, small or blurred to be compared."""

    box: Box
    vector: tuple[float, ...]
    clear: bool


@dataclass(slots=True, eq=False)
class Followed:
    """One face for as long as it is followed. What was measured of it goes with it."""

    number: int
    look: Look
    #: What it was when it was last seen clearly.
    clear: Look | None = None
    person: str | None = None
    pictures: int = 1
    missed: int = 0
    joined: Joined = "new"
    steady: float | None = None
    _sure: deque[str | None] = field(default_factory=lambda: deque(maxlen=LOOKED))

    @property
    def known_for(self) -> int:
        return self._sure.count(self.person)

    def saw(self, look: Look, joined: Joined, steady: float) -> None:
        self.look, self.joined, self.steady = look, joined, steady
        self.clear = look if look.clear else self.clear
        self.pictures += 1
        self.missed = 0

    def sure_of(self, person: str | None) -> bool:
        """Take in this picture's sure answer, and say whether it is now the face's name."""
        self._sure.append(person)
        if person is None or person == self.person:
            return False
        self.person = None  # surely somebody else, whom two pictures must bear out
        return self._sure.count(person) >= HOLDS

    def lose_name(self) -> None:
        self.person = None
        self._sure.clear()


@dataclass(frozen=True, slots=True)
class _Way:
    """One way for a followed face to go on: the surer the kind, then the nearer, the better."""

    kind: int
    fit: float
    old: Followed
    new: int
    like: float


class Following:
    """The faces of one call while its camera is on."""

    def __init__(self) -> None:
        self.faces: list[Followed] = []
        #: Whose face was followed to its end since this was last asked.
        self._left: list[str] = []
        self._numbers = 0

    def end(self) -> None:
        """The camera is off: nobody is followed any more. Numbers are not given twice."""
        self.faces, self._left = [], []

    def left(self) -> tuple[str, ...]:
        """Who has left and is not there by another face; asked once."""
        here = {face.person for face in self.faces}
        gone, self._left = tuple(dict.fromkeys(p for p in self._left if p not in here)), []
        return gone

    def follow(self, looks: Sequence[Look]) -> list[Followed]:
        """The followed face that each face of the next picture is, in their order."""
        given: dict[int, Followed] = {}
        ways = sorted((way for old in self.faces for i, look in enumerate(looks)
                       if (way := _way(old, i, look)) is not None),
                      key=lambda way: (-way.kind, -way.fit, way.old.number, way.new))
        done: set[Followed] = set()
        for way in ways:
            if way.old in done or way.new in given:
                continue
            open_ways = [other for other in ways if other.kind == way.kind and other is not way
                         and other.old not in done and other.new not in given
                         and (other.old is way.old) != (other.new == way.new)]
            unsure = [other for other in open_ways if way.fit - other.fit < (
                DOUBT_LIKE if way.kind else DOUBT_NEAR)]
            if unsure:  # which is which cannot be told, so none of them goes on
                for old in {way.old, *(other.old for other in unsure)}:
                    done.add(old)
                    old.missed = GONE
                    old.lose_name()
                continue
            done.add(way.old)
            given[way.new] = way.old
            way.old.saw(looks[way.new], "likeness" if way.kind else "place", way.like)
        for old in self.faces:
            if old not in done:
                old.missed += 1
                old.sure_of(None)
                if any(i not in given and look.clear and old.clear is not None
                       and _apart(old.look.box, look.box) <= IN_PLACE
                       for i, look in enumerate(looks)):
                    old.missed = GONE  # somebody else is where they were
        self._left += [old.person for old in self.faces if old.missed >= GONE and old.person]
        self.faces = [old for old in self.faces if old.missed < GONE]
        return [given.get(i) or self._begin(look) for i, look in enumerate(looks)]

    def _begin(self, look: Look) -> Followed:
        self._numbers += 1
        face = Followed(self._numbers, look, clear=look if look.clear else None)
        self.faces.append(face)
        return face

    def name(self, sure: Sequence[tuple[Followed, str | None]]) -> None:
        """Take in whom each face of the picture surely is. Two faces never have one name."""
        for face, person in sure:
            if face.sure_of(person):
                for other in self.faces:
                    if other.person == person:
                        other.lose_name()
                face.person = person

    def only(self, nameable: Collection[str]) -> None:
        """Whoever may not be named now is somebody she does not know, from this picture on."""
        for face in self.faces:
            if face.person is not None and face.person not in nameable:
                face.lose_name()


def _way(old: Followed, i: int, look: Look) -> _Way | None:
    """How `look` may be the followed face `old`, or None when it is not."""
    was = old.clear or old.look
    like = math.sumprod(was.vector, look.vector)
    apart = _apart(old.look.box, look.box)
    if like >= SAME:
        return _Way(2, like, old, i, like)
    if apart > NEAR:
        return None
    if like >= ALIKE:
        return _Way(1, like, old, i, like)
    if look.clear and old.clear is not None:
        return None  # both were seen clearly, and they are not one
    return _Way(0, 1 - apart / NEAR, old, i, like)


def _apart(one: Box, other: Box) -> float:
    """How far apart two faces are, in widths and heights of a face."""
    width, height = (one[2] + other[2]) / 2, (one[3] + other[3]) / 2
    across = (one[0] + one[2] / 2) - (other[0] + other[2] / 2)
    down = (one[1] + one[3] / 2) - (other[1] + other[3] / 2)
    return math.hypot(across / width, down / height) if width > 0 and height > 0 else math.inf
