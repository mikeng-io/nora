"""Faces found in held pictures, the references learned from them, and each matcher's settings.

Pure values: recognition learns and decides with these and nothing else. Vectors are compared
only within one matcher's fingerprint; mixing fingerprints is refused, never compared.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Verdict = Literal["sure", "possible", "unknown"]
NotLearned = Literal[
    "too_few_posts", "too_few_occasions", "no_clear_lead", "withheld", "no_clear_picture"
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
    def order(self) -> tuple[str, int, str, str, datetime, tuple[float, ...]]:
        """A total order over faces, so no result depends on the order they arrived in."""
        return (self.picture, self.index, self.occasion, self.poster, self.at, self.vector)


@dataclass(frozen=True, slots=True)
class Reference:
    """A learned face of one person; `face` says which picture and occasion it came from."""

    person: str
    face: Face


@dataclass(frozen=True, slots=True)
class Confirmation:
    """A person's own "that's me" on one face: one more post of theirs."""

    person: str
    picture: str
    index: int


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
    # - 0.5 x occasions in others' posts, with at least 3 own occasions of the face.
    min_occasions: int = 3
    alone_weight: float = 1.0
    against_weight: float = 0.5

    # These four were set on real labelled faces, 250 to 400 random subsets per setting. 8-15
    # posts each: 477 right, 5 wrong; 15-30: 989 right, 0 wrong; half the members never posting,
    # 15-30: 500 right, 1 wrong; all posts: 0 wrong.
    group_distance: float = 0.62
    min_lead: float = 2.0
    min_face_occasions: int = 12
    max_runner_up_share: float = 0.7
    # Every wrong name came from one couple, so these say little about other couples.

    # One face split into two groups, centres at 0.66 and sharing no picture, while every two
    # different people's centres were 0.43 or less. That one split face is all the evidence.
    same_face_similarity: float = 0.55
    # Above the 12 occasions a person needs, so references alone can lose one and stay learned.
    max_references: int = 20
    # Not set by the trial: floors for a reference picture; sharpness is in the finder's own unit.
    reference_min_size_px: int = 40
    reference_min_detector_score: float = 0.9
    reference_min_sharpness: float = 0.0
    # From the trial: "sure" near similarity 0.48 to the nearest reference, and 0.40 its lowest
    # cut tried. The lead over the second-nearest person was not set by the trial.
    sure_similarity: float = 0.48
    possible_similarity: float = 0.40
    sure_lead: float = 0.05

    def __post_init__(self) -> None:
        if not self.matcher:
            raise ValueError("settings belong to one matcher")
        if not 0.0 < self.group_distance < 2.0:
            raise ValueError("group distance is a cosine distance between 0 and 2")
        if min(self.min_occasions, self.min_face_occasions, self.max_references) < 1:
            raise ValueError("at least one occasion and one reference")
        if not -1.0 <= self.same_face_similarity <= 1.0:
            raise ValueError("same-face similarity is a cosine similarity")
        if not 0.0 <= self.max_runner_up_share <= 1.0:
            raise ValueError("the runner-up's share of the winner's score is between 0 and 1")
        if min(self.alone_weight, self.against_weight, self.min_lead, self.sure_lead) < 0.0:
            raise ValueError("weights and leads are not negative")
        if not -1.0 <= self.possible_similarity <= self.sure_similarity <= 1.0:
            raise ValueError("possible begins at or below sure, both cosine similarities")
