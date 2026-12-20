"""Value types shared by the image generation port."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ImageReference:
    """Accept a held conversation marker only, never a URL or raw input. On a local miss the
    operator's canonical self portrait alone may resolve across rooms by full SHA-256."""

    marker_code: str


# Supply the resolver per turn to confine ordinary lookups to the caller's conversation.
ReferenceResolver = Callable[[str], Awaitable[bytes | None]]


@dataclass(frozen=True)
class ImageSize:
    """Provider-independent resolution tier and aspect ratio."""

    tier: Literal["small", "medium", "large"] = "medium"
    aspect_ratio: Literal["1:1", "16:9", "9:16", "3:2", "2:3"] = "1:1"


@dataclass(frozen=True)
class ImageResult:
    """Image generation result distinguishing no output from provider unavailability."""

    status: Literal["ok", "nothing_found", "unavailable"]
    artifact: str | None = None
    provider: str = ""
    # Never guessed as quota or auth from a 403 status alone.
    reason: str = ""
    raw: bytes | None = None
    media_type: str = ""
