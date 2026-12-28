"""The faces of a live call's camera, held together from one picture to the next
(docs/design/voice/live-call.md «Who is in the picture»). A name belongs to a followed face. It is
won by sure answers in several pictures, kept while the face is followed, and lost in any doubt."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from nora.domain.in_view import Box, Joined

#: Of a face's last pictures, a name must be sure in so many. After so many clear ones in a row
#: that are not sure of it, it is lost.
LOOKED, HOLDS = 4, 2
#: How like its person's pictures a named face must be whenever it is seen clearly. In real clips
#: 95 in 100 were over 0.53, and as many were under 0.41 to anybody else.
ITS_PERSON = 0.40
#: In so many pictures in a row without it, a face has left.
GONE = 3
#: Likeness of a face to what it was: enough by itself, or near where it was. In real clips a face
#: was, a second later, 0.85 to 0.93 like itself at the median, and over 0.62 nine times in ten.
SAME, ALIKE = 0.60, 0.40
#: How far a face that is alike moves between two pictures, and how near is its own place, in faces.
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
    #: Clear pictures in a row that were not sure of its name.
    _unsure: int = 0

    @property
    def known_for(self) -> int:
        return self._sure.count(self.person)

    def saw(self, look: Look, joined: Joined, steady: float) -> None:
        self.look, self.joined, self.steady = look, joined, steady
        self.clear = look if look.clear else self.clear
        self.pictures += 1
        self.missed = 0

    def sure_of(self, person: str | None, like: float | None = None) -> bool:
        """Take in this picture's sure answer and, where the face was seen clearly, how like it is
        to the pictures of whom it is named as. Say whether the answer is now its name."""
        self._sure.append(person)
        if self.person is not None and like is not None:
            self._unsure = 0 if person == self.person else self._unsure + 1
            if like < ITS_PERSON or self._unsure >= LOOKED:
                self.lose_name()
                self._sure.append(person)
        if person is None or person == self.person:
            return False
        self.person = None  # surely somebody else, whom two pictures must bear out
        self._unsure = 0
        return self._sure.count(person) >= HOLDS

    def lose_name(self) -> None:
        self.person = None
        self._unsure = 0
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
        doubtful: set[int] = set()
        for way in ways:
            if way.old in done or way.new in given or way.new in doubtful:
                continue
            open_ways = [other for other in ways if other.kind == way.kind and other is not way
                         and other.old not in done and other.new not in given
                         and (other.old is way.old) != (other.new == way.new)]
            unsure = [other for other in open_ways if way.fit - other.fit < (
                DOUBT_LIKE if way.kind else DOUBT_NEAR)]
            if unsure:  # which is which cannot be told, so none of them goes on
                doubtful |= {way.new, *(other.new for other in unsure)}
                for old in {way.old, *(other.old for other in unsure)}:
                    done.add(old)
                    old.missed = GONE
                    old.lose_name()
                continue
            done.add(way.old)
            given[way.new] = way.old
            way.old.saw(looks[way.new], "likeness" if way.kind else "place", way.like)
        if any(old not in done and not old.missed and old.pictures >= HOLDS
               for old in self.faces):
            # Somebody is not where they were: the camera may have moved, and with it every place.
            for old in given.values():
                if old.joined == "place":
                    old.lose_name()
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

    def here(self) -> list[Followed]:
        """Who is there: whoever was seen more than once, for a face of one picture may be none, and
        is not missing since before another began, who may be the same one."""
        return [face for face in self.faces if face.pictures >= HOLDS and not (
            face.missed and any(other.pictures <= face.missed and not other.missed
                                for other in self.faces))]

    def shows_a_new_face(self) -> bool:
        """Whether a face of the newest picture is seen for the first time."""
        return any(face.pictures < HOLDS and not face.missed for face in self.faces)

    def _begin(self, look: Look) -> Followed:
        self._numbers += 1
        face = Followed(self._numbers, look, clear=look if look.clear else None)
        self.faces.append(face)
        return face

    def name(self, sure: Sequence[tuple[Followed, str | None, float | None]]) -> None:
        """Take in of each face of the picture whom it surely is, and how like it is to whom it is
        named as, None where it was not seen clearly. Two faces never have one name."""
        for face, person, like in sure:
            if face.sure_of(person, like):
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
    if (look.clear and old.clear is not None) or old.missed or apart > IN_PLACE:
        return None  # both were seen clearly and are not one, or anybody may have come there
    return _Way(0, 1 - apart / NEAR, old, i, like)


def _apart(one: Box, other: Box) -> float:
    """How far apart two faces are, in widths and heights of a face."""
    width, height = (one[2] + other[2]) / 2, (one[3] + other[3]) / 2
    across = (one[0] + one[2] / 2) - (other[0] + other[2] / 2)
    down = (one[1] + one[3] / 2) - (other[1] + other[3] / 2)
    return math.hypot(across / width, down / height) if width > 0 and height > 0 else math.inf
