"""A small copy: a picture, or a video's still, made once from held bytes so a list need not send
the originals. It is upright, carries nothing the original said about itself, and goes with it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

Made_co = TypeVar("Made_co", covariant=True)
Made_contra = TypeVar("Made_contra", contravariant=True)

#: The long side of a small copy, in pixels; a smaller original keeps its size.
LONG_SIDE = 640
#: The most an original may be to be decoded, in bytes and in pixels.
MOST_PICTURE_BYTES = 32 * 1024 * 1024
MOST_VIDEO_BYTES = 100 * 1024 * 1024
MOST_PIXELS = 40_000_000
#: What making one copy may take before it is stopped, in seconds and in bytes of memory.
MAKE_SECONDS = 30.0
MOST_MEMORY = 1024 * 1024 * 1024
#: Tries that may fail for a passing reason before an original is given up on.
MOST_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class Original:
    """A held medium that needs a small copy; `size` is 0 when nobody recorded it."""

    sha256: str
    media_type: str
    size: int

    @property
    def is_video(self) -> bool:
        return self.media_type.startswith("video/")

    @property
    def too_large(self) -> bool:
        return self.size > (MOST_VIDEO_BYTES if self.is_video else MOST_PICTURE_BYTES)


@dataclass(frozen=True, slots=True)
class MadeCopy:
    """A small copy's bytes and size, with its original's size upright and a video's length."""

    data: bytes
    width: int
    height: int
    original_width: int
    original_height: int
    seconds: float | None = None


@dataclass(frozen=True, slots=True)
class Leaving:
    """A small copy to delete, and whether anything else names the same bytes."""

    original: str
    sha256: str
    named_elsewhere: bool


class CannotBeMadeError(Exception):
    """The original's own bytes give no such copy, small or clean, now or later. `size` is its
    width and height upright, when they could be told all the same."""

    def __init__(self, size: tuple[int, int] | None = None) -> None:
        super().__init__()
        self.size = size


class MakingFailedError(Exception):
    """It ran out of memory, or its decoder failed: another try may go better."""


class SmallCopyMaker(Protocol[Made_co]):
    """Makes a small copy, or a clean film."""

    async def make(self, data: bytes, *, video: bool) -> Made_co:
        """Raises `CannotBeMadeError`, `MakingFailedError` when another try may go better, or
        anything else when it could not start, which is no fault of the original. Cancelled, it
        stops at once whatever it runs."""
        ...


class SmallCopyStore(Protocol[Made_contra]):
    """Which held media have a small copy, over every unit's readable posts and rooms; or which
    videos of shared rooms have a clean film."""

    async def without_copy(self, *, limit: int) -> tuple[Original, ...]:
        """Readable media with none and not given up on: the newest never tried, then the one
        tried longest ago, so that no number of failures keeps another waiting."""
        ...

    async def begin(self, original: str, sha256: str, made: Made_contra) -> bool:
        """Name the bytes before they are stored. False when another process already did."""
        ...

    async def keep(self, copies: Mapping[str, str]) -> None:
        """The bytes of these are stored (original to copy), so they may be shown; whoever may
        see one is told once for all of them."""
        ...

    async def rest(self, original: str) -> None:
        """Leave it alone for a while, counting nothing against it."""
        ...

    async def failed(
        self, original: str, *, for_good: bool, size: tuple[int, int] | None,
    ) -> None: ...

    async def let_go(self) -> None:
        """Stop showing every copy whose original no unit may read any more."""
        ...

    async def leaving(self, *, limit: int) -> Sequence[Leaving]:
        """Copies whose bytes are to be deleted, never one still being written."""
        ...

    async def gone(self, original: str) -> None: ...
