"""Share failure wording across providers so switching vendors cannot change how the model
understands an unavailable read.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlsplit

from ...domain.blocks import wrap_outside_text

__all__ = [
    "MAX_IMAGE_LINKS", "UNAVAILABLE_FETCH", "UNAVAILABLE_SEARCH", "clamp_chars",
    "image_links", "wrap",
]

# Re-export the domain wrapper to keep outside-text handling consistent across providers.
wrap = wrap_outside_text


def clamp_chars(text: str, max_chars: int) -> tuple[str, bool]:
    """Clamp `text` to `max_chars`, stating whether it was truncated."""
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


#: How many picture links one fetched page hands back. A result is re-sent on
#: every later model call, so the list is bounded like the text beside it.
MAX_IMAGE_LINKS = 8
_MAX_LINK_CHARS = 2000
# Keep supported raster links only because vendors also return pages and unrelated links that
# would waste media fetches.
_PICTURE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
# Many image CDNs serve a picture from an extensionless path and say so in the
# query (`?w=800`, `?fm=jpg`, `=w800-h600` on a Google host is the exception below)
# or by the host's job. A page link carries none of these.
_RESIZE_PARAMS = frozenset({"w", "h", "width", "height", "fm", "format", "auto", "q"})
_IMAGE_HOST_LABELS = frozenset({"images", "image", "img", "photos", "i"})
_IMAGE_HOST_SUFFIXES = (
    ".googleusercontent.com", ".cloudinary.com", ".imgix.net", "miro.medium.com",
)


def _names_a_picture(link: str) -> bool:
    parts = urlsplit(link)
    path = parts.path.lower()
    host = (parts.hostname or "").lower()
    if path.endswith(_PICTURE_EXTENSIONS) or "/_next/image" in path:
        return True
    if _RESIZE_PARAMS & {k.lower() for k, _ in parse_qsl(parts.query)}:
        return True
    return host.split(".")[0] in _IMAGE_HOST_LABELS or host.endswith(_IMAGE_HOST_SUFFIXES)


def image_links(raw: Any, limit: int = MAX_IMAGE_LINKS) -> list[str]:
    """Return plausible HTTP image candidates and ignore unsupported links. The eventual
    download still needs verification.
    """
    if not isinstance(raw, list):
        return []
    seen: dict[str, None] = {}
    for item in raw:
        if isinstance(item, dict):
            item = item.get("url")
        if not isinstance(item, str):
            continue
        link = item.strip()
        if (
            link.startswith(("http://", "https://"))
            and len(link) <= _MAX_LINK_CHARS
            and _names_a_picture(link)
        ):
            seen.setdefault(link)
        if len(seen) >= limit:
            break
    return list(seen)


UNAVAILABLE_SEARCH: dict[str, Any] = {
    "status": "unavailable",
    "note": "I couldn't run that search just now. Say so, and don't answer as "
            "if you'd looked it up.",
}

UNAVAILABLE_FETCH: dict[str, Any] = {
    "status": "unavailable",
    "note": "I couldn't open that link just now. Say so, and don't answer as "
            "if you'd read it.",
}
