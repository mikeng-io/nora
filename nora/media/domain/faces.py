"""Faces found in held pictures, the references learned from them, and each matcher's settings.

Pure values: recognition learns and decides with these and nothing else. Vectors are compared
only within one matcher's fingerprint; mixing fingerprints is refused, never compared.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

Verdict = Literal["sure", "possible", "unknown"]
NotLearned = Literal[
    "too_few_posts", "too_few_occasions", "no_clear_lead", "no_clear_picture"
]
FaceKey = tuple[str, int]

_UNIT_TOLERANCE = 1e-3


@dataclass(frozen=True, slots=True)
class Face:
    """One face found in a held picture, with every fact learning weighs about it."""

    vector: tuple[float, ...]
    matcher: str
    picture: str
    index: int
    occasion: str
    at: datetime
    poster: str
    alone: bool
    size_px: int
    detector_score: float
    sharpness: float

    def __post_init__(self) -> None:
        if not (self.matcher and self.picture and self.occasion and self.poster):
            raise ValueError("a face names its matcher, picture, occasion and poster")
        if (
            not self.vector
            or abs(math.sqrt(math.sumprod(self.vector, self.vector)) - 1.0) > _UNIT_TOLERANCE
        ):
            raise ValueError("a face vector is a unit vector")
        if self.index < 0 or self.size_px <= 0:
            raise ValueError("a face has a position in its picture and a size")
        if self.at.tzinfo is None:
            raise ValueError("a face's time carries its zone")

    @property
    def key(self) -> FaceKey:
        return (self.picture, self.index)

    @property
    def medium(self) -> str:
        """The held picture, or the video that `picture` is a frame of."""
        return self.picture.partition("#")[0]

    @property
    def order(self) -> tuple[str, int, str, str, datetime, tuple[float, ...]]:
        """A total order over faces, so no result depends on the order they arrived in."""
        return (self.picture, self.index, self.occasion, self.poster, self.at, self.vector)


@dataclass(frozen=True, slots=True)
class Reference:
    """A face of one person; `face` says which picture and occasion it came from, and
    `learned` whether Nora's own learning bears it out, or only its person's word does. `refused`
    are the pictures and videos that its person said do not show them."""

    person: str
    face: Face
    learned: bool = True
    refused: frozenset[str] = frozenset()

    def reaches(self, face: Face) -> bool:
        """Whether it may say whose `face` is: a mere claim does in that same picture and in its
        person's own posts, what is learned everywhere. Both name people by their canonical id."""
        return face.medium not in self.refused and (
            self.learned or face.poster == self.person or face.picture == self.face.picture)


@dataclass(frozen=True, slots=True)
class Confirmation:
    """A person's own "that's me" on one face: one more post of theirs. `poster_known` is false
    when its picture is gone and nobody recorded that the person had posted it."""

    person: str
    picture: str
    index: int
    poster_known: bool = True


@dataclass(frozen=True, slots=True)
class Refusal:
    """A picture a person refused or removed: never used for them again."""

    person: str
    picture: str


@dataclass(frozen=True, slots=True)
class Learning:
    """What one run learned: references per learned person, and why the others were not."""

    references: dict[str, tuple[Reference, ...]]
    not_learned: dict[NotLearned, int]


@dataclass(frozen=True, slots=True)
class Answer:
    """One answer for a picture or video: who its faces are, if anyone; `faces` are their keys."""

    verdict: Verdict
    faces: tuple[FaceKey, ...]
    nearest: Reference | None
    similarity: float | None

    @property
    def person(self) -> str | None:
        return self.nearest.person if self.nearest else None


@dataclass(frozen=True, slots=True)
class MatcherSettings:
    """Every threshold recognition uses for one matcher; the defaults are SFace's."""

    matcher: str
    # From the SFace trial over 410 real faces: own occasions + own occasions alone
    # - against_weight x occasions in others' posts, with at least 3 own occasions of the face.
    min_occasions: int = 3
    # One poster's posts closer together than this are one occasion; 3 to 20 hours learn alike.
    occasion_gap: timedelta = timedelta(hours=6)
    alone_weight: float = 1.0

    # These five were set on real labelled faces, right/wrong over 400 random subsets each: 8-15
    # posts per person 575/2, half the members never posting 269/1; 15-30 posts 1378/0, half
    # silent 620/1; all posts, half silent 653/0; all posts, everyone 4/0.
    against_weight: float = 0.25
    group_distance: float = 0.62
    min_face_occasions: int = 12
    min_lead: float = 2.0
    min_lead_share: float = 0.3
    # Every wrong name came from one couple, so these say little about other couples.

    # Above the 12 occasions a person needs, so references alone can lose one and stay learned.
    max_references: int = 20
    # Not set by the trial: floors for a reference picture; sharpness is in the finder's own unit.
    reference_min_size_px: int = 40
    reference_min_detector_score: float = 0.9
    reference_min_sharpness: float = 0.0
    # From the trial, over all 63 ways that some of its 6 people said yes: at 0.48 two faces of
    # somebody who had not were given another's name, at 0.50 none and 66% of the faces were
    # named, at 0.52 none and 60%. 0.52 leaves room, for others are not weighed against. 0.40 was
    # the lowest cut tried. The lead over the second-nearest person was not set by the trial.
    sure_similarity: float = 0.52
    possible_similarity: float = 0.40
    sure_lead: float = 0.05

    def __post_init__(self) -> None:
        if not self.matcher:
            raise ValueError("settings belong to one matcher")
        if not 0.0 < self.group_distance < 2.0:
            raise ValueError("group distance is a cosine distance between 0 and 2")
        if min(self.min_occasions, self.min_face_occasions, self.max_references) < 1:
            raise ValueError("at least one occasion and one reference")
        if not 0.0 <= self.min_lead_share <= 1.0:
            raise ValueError("the lead's share of the person's own score is between 0 and 1")
        if min(self.alone_weight, self.against_weight, self.min_lead, self.sure_lead) < 0.0:
            raise ValueError("weights and leads are not negative")
        if not -1.0 <= self.possible_similarity <= self.sure_similarity <= 1.0:
            raise ValueError("possible begins at or below sure, both cosine similarities")
