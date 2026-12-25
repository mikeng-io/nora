"""A clean film: a video somebody sent, with the same pictures and sound and nothing its camera
wrote beside them, so that whoever may view a shared room can play it."""

from __future__ import annotations

from dataclasses import dataclass

#: What every clean film is, whatever it was sent as.
FILM_TYPE = "video/mp4"


@dataclass(frozen=True, slots=True)
class FilmFacts:
    """How large it is upright, how long, and what it is encoded with, as RFC 6381 writes it."""

    width: int
    height: int
    seconds: float
    codecs: str


@dataclass(frozen=True, slots=True)
class MadeFilm:
    """The bytes of a clean film that was read back, and its facts."""

    data: bytes
    facts: FilmFacts


@dataclass(frozen=True, slots=True)
class CleanFilm:
    """A held clean film, by the hash of its bytes."""

    sha256: str
    size: int
    facts: FilmFacts
