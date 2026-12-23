"""Finding faces: what the face recogniser says about one held picture.

Three answers, never mixed: faces with their vectors, nothing found, or unavailable with a
reason. A picture that cannot be decoded is unavailable, never nothing found, so an empty
picture is a claim the matcher actually made.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

FaceStatus = Literal["ok", "nothing_found", "unavailable"]
FaceUnavailable = Literal[
    "unreachable", "timeout", "busy", "failed", "bad_response", "undecodable", "too_large",
]

#: SFace's vector width.
FACE_DIMENSIONS = 128


@dataclass(frozen=True, slots=True)
class FoundFace:
    """One face: its box in the oriented picture, the detector's score, its short side in
    pixels, a sharpness measure, how turned it is (0 facing, about ±0.5 in profile) and its
    unit-length vector."""

    box: tuple[int, int, int, int]
    score: float
    size: int
    sharpness: float
    turn: float
    vector: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.vector) != FACE_DIMENSIONS or not math.isclose(
                math.fsum(v * v for v in self.vector), 1.0, abs_tol=1e-4):
            raise ValueError("a face vector is 128 numbers of unit length")
        if self.size <= 0 or not 0 <= self.score <= 1:
            raise ValueError("a face has a positive size and a score in [0, 1]")


@dataclass(frozen=True, slots=True)
class FaceResult:
    """`fingerprint` names the matcher that answered; vectors with different fingerprints are
    never compared. `width` and `height` are the oriented picture's, which the boxes are in.
    `truncated` says more faces were found than were measured."""

    status: FaceStatus
    faces: tuple[FoundFace, ...] = ()
    fingerprint: str = ""
    width: int = 0
    height: int = 0
    truncated: bool = False
    reason: FaceUnavailable | None = None

    def __post_init__(self) -> None:
        answered = self.status != "unavailable"
        if answered != bool(self.fingerprint) or answered == (self.reason is not None):
            raise ValueError("an answer names its matcher; only unavailable has a reason")
        if answered != (self.width > 0 and self.height > 0):
            raise ValueError("an answer says how large the picture is")
        if (self.status == "ok") != bool(self.faces):
            raise ValueError("ok carries faces and nothing else does")


@runtime_checkable
class FaceFinder(Protocol):
    """Finds and measures every face in one picture. Never raises for a bad picture."""

    async def find_faces(self, data: bytes) -> FaceResult: ...
