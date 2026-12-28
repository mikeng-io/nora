"""What recognition tells a live call about its camera (docs/design/voice/live-call.md «Who is in
the picture»): each picture's faces as they are followed, and who is there once that has changed."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

#: Left, top, width and height, each as a share of the picture's width or height.
Box = tuple[float, float, float, float]
#: How a face was joined to the one before it: by its likeness to that, by its place alone, or not.
Joined = Literal["likeness", "place", "new"]


@dataclass(frozen=True, slots=True)
class FaceInPicture:
    """One face of one picture. `number` is that of the followed face and stays with it. What is
    measured is told of everybody, `likeness` to a person's references only of whom is named.
    `by_caller`: the name is what the caller said in this call, and of nobody she knows."""

    number: int
    name: str | None
    box: Box
    joined: Joined
    pictures: int
    steady: float | None
    likeness: float | None
    score: float
    turn: float
    sharpness: float
    size: int
    by_caller: bool = False


@dataclass(frozen=True, slots=True)
class PictureLookedAt:
    """One picture's faces. `picture` is the number it came with."""

    picture: int
    faces: tuple[FaceInPicture, ...]
    took_seconds: float


@dataclass(frozen=True, slots=True)
class PersonInView:
    """Somebody in view, the leftmost first; without a name she does not know them."""

    number: int
    name: str | None
    came_back: bool = False
    by_caller: bool = False


@dataclass(frozen=True, slots=True)
class WhoIsInView:
    """Who is there now, told whenever that has changed. `known` is false while nobody can tell.
    `may_be_caller`: one is there whom she does not know, and the caller she does not see."""

    known: bool
    people: tuple[PersonInView, ...] = ()
    left: tuple[str, ...] = ()
    may_be_caller: bool = False


def may_mean(said: str, called: str) -> bool:
    """Whether a name that is said may be that of somebody `called` so: every word of it is one of
    theirs, or, where names are written without spaces, it is a part of theirs."""
    one, other = _words(said), _words(called)
    return bool(one) and (
        set(one) <= set(other) or "".join(one) == "".join(other)
        or (not said.isascii() and "".join(one) in "".join(other)))


def _words(name: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", name).casefold())
