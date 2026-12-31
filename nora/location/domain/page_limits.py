"""What somebody's own pages and web chat leave out of where people were, though Clearance would let
it be told. Each limit only ever takes away."""

from __future__ import annotations

from collections.abc import Iterable


def habit_told(viewer: str, person: str) -> bool:
    """Whether a habit of `person`, or a place, an hour or a route worked out from one, may be told
    to `viewer`: a room may hear of days, and what is usual says where somebody will be when
    nobody is told."""
    return viewer == person


def home_told(viewer: str, person: str, circles: Iterable[frozenset[str]]) -> bool:
    """Whether `viewer` may be told which place is the home of `person`: that is where they are
    every night, and they told it to those they share with and not to a whole group."""
    return viewer == person or any({viewer, person} <= sharing for sharing in circles)
