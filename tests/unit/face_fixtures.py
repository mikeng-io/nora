"""Generated faces for recognition tests: no real picture, person or vector.

Each identity is a random unit vector; each photo of it is that vector with noise, which puts two
photos of one identity near similarity 0.7 and two identities near 0.
"""

from __future__ import annotations

import itertools
import math
import random
from datetime import UTC, datetime, timedelta

from nora.media.domain.faces import Face, FaceKey, MatcherSettings

DIM = 128
MATCHER = "sface-generated"
SETTINGS = MatcherSettings(matcher=MATCHER)
T0 = datetime(2026, 1, 1, tzinfo=UTC)
_NOISE = 0.055


def unit(values: list[float]) -> tuple[float, ...]:
    norm = math.sqrt(math.fsum(x * x for x in values))
    return tuple(x / norm for x in values)


class Album:
    """Builds posts of generated identities and remembers which identity each face is."""

    def __init__(self, seed: int = 7, matcher: str = MATCHER) -> None:
        self.rng = random.Random(seed)
        self.matcher = matcher
        self.bases: dict[str, tuple[float, ...]] = {}
        self.truth: dict[FaceKey, str] = {}
        self.faces: list[Face] = []
        self._n = itertools.count()

    def base(self, who: str) -> tuple[float, ...]:
        if who not in self.bases:
            self.bases[who] = unit([self.rng.gauss(0, 1) for _ in range(DIM)])
        return self.bases[who]

    def photo(self, who: str) -> tuple[float, ...]:
        return unit([b + self.rng.gauss(0, _NOISE) for b in self.base(who)])

    def post(
        self,
        poster: str,
        *who: str,
        occasion: str | None = None,
        picture: str | None = None,
        day: int | None = None,
        profile: bool = False,
        size: int = 120,
        vectors: tuple[tuple[float, ...], ...] | None = None,
    ) -> list[Face]:
        """One picture by `poster` showing the identities `who`, in a new post unless given."""
        n = next(self._n)
        picture = picture or f"pic-{n}"
        made = [
            Face(
                vector=vectors[i] if vectors else self.photo(identity),
                matcher=self.matcher,
                picture=picture,
                index=i,
                occasion=occasion or f"post-{n}",
                at=T0 + timedelta(days=n if day is None else day),
                poster=poster,
                alone=len(who) == 1,
                profile_picture=profile,
                size_px=size,
                detector_score=0.95,
                sharpness=100.0,
            )
            for i, identity in enumerate(who)
        ]
        for face, identity in zip(made, who, strict=True):
            self.truth[face.key] = identity
        self.faces.extend(made)
        return made

    def posts(self, poster: str, count: int, *who: str) -> None:
        for _ in range(count):
            self.post(poster, *who)


def blended(similarities: dict[int, float]) -> tuple[float, ...]:
    """A unit vector at similarity `similarities[k]` to axis k; the rest on the last axis."""
    v = [0.0] * DIM
    for k, s in similarities.items():
        v[k] = s
    v[DIM - 1] = math.sqrt(1.0 - math.fsum(s * s for s in similarities.values()))
    return tuple(v)


def axis(k: int) -> tuple[float, ...]:
    return blended({k: 1.0})
