"""Use one parser for shared links and reads so they name the same target. Require instagram.com
or www.instagram.com exactly because suffixes can lead elsewhere. Reject credentials, ports and
non-HTTP(S) links. Check whole ASCII path segments to reject lookalikes and discard queries and
fragments.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal
from urllib.parse import SplitResult, parse_qsl, unquote, urlsplit

from .url_origin import origin_ok

#: What a link can name. A `reel` is a `post` to the bridge (one route,
#: `GET /posts/{shortcode}`); the kinds are kept apart here because the
#: transcript says which one was shared.
LinkKind = Literal["profile", "post", "reel", "story"]

#: The hosts a link may name, exactly (module docstring).
INSTAGRAM_HOSTS = frozenset({"instagram.com", "www.instagram.com"})

# One charset per path segment, each the whole of what that segment can hold.
# `fullmatch`, never `match`: a segment that is a valid shortcode followed by
# anything else is not one.
SHORTCODE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
USERNAME_RE = re.compile(r"[A-Za-z0-9._]{1,30}")
STORY_PK_RE = re.compile(r"[0-9]{1,25}")
# Require a nondigit because a numeric handle could smuggle an igid past checks that allow
# ordinary numbers.
_HAS_NON_DIGIT = re.compile(r"[^0-9]")

#: Exclude reserved routes because a single path segment need not identify a profile.
_RESERVED_FIRST_SEGMENTS = frozenset({
    "about", "accounts", "api", "challenge", "developer", "direct",
    "directory", "emails", "explore", "graphql", "legal", "locations", "p",
    "privacy", "reel", "reels", "session", "stories", "terms", "tv", "web",
})

#: Exclude highlights because the route otherwise looks like a story by a valid username.
_NOT_A_STORY_OWNER = frozenset({"highlights"})


def is_handle(value: str) -> bool:
    """Apply the same nondigit and character requirements to every handle source so public ids
    cannot enter through a weaker path.
    """
    return bool(USERNAME_RE.fullmatch(value)) and bool(_HAS_NON_DIGIT.search(value))


@dataclass(frozen=True)
class InstagramLink:
    """Validated path segments safe for bridge queries. A story ring names the user's current
    stories as a whole.
    """

    kind: LinkKind
    key: str
    story_pk: str = ""

    @property
    def url(self) -> str:
        """The link rebuilt on the fixed origin: no query, no fragment. A
        `/reels/` link is rebuilt on the singular `/reel/`."""
        if self.kind == "profile":
            path = f"/{self.key}/"
        elif self.kind == "reel":
            path = f"/reel/{self.key}/"
        elif self.kind == "post":
            path = f"/p/{self.key}/"
        elif self.story_pk:
            path = f"/stories/{self.key}/{self.story_pk}/"
        else:
            path = f"/stories/{self.key}/"
        return f"https://www.instagram.com{path}"


def _split(url: object) -> tuple[SplitResult, list[str]] | None:
    """Split a readable URL into parts and segments, ignoring one trailing slash."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    path = parts.path
    if path.endswith("/"):
        path = path[:-1]
    segments = path[1:].split("/") if path.startswith("/") else []
    return parts, segments


def _shape(segments: list[str], *, story_ring: bool = True) -> LinkKind | None:
    if len(segments) == 2 and segments[0] in ("reel", "reels"):
        return "reel"
    if len(segments) == 2 and segments[0] == "p":
        return "post"
    if len(segments) == 3 and segments[0] == "stories":
        return "story"
    if story_ring and len(segments) == 2 and segments[0] == "stories":
        return "story"
    if len(segments) == 1 and segments[0] and segments[0].lower() not in _RESERVED_FIRST_SEGMENTS:
        return "profile"
    return None


def link_shape(url: object, *, story_ring: bool = True) -> LinkKind | None:
    """Label path shape only. Require parse_link before reading because this classification
    checks neither host nor characters. Disable story rings where a single story is required.
    """
    split = _split(url)
    return None if split is None else _shape(split[1], story_ring=story_ring)


def _origin_ok(parts: SplitResult) -> bool:
    return origin_ok(parts, INSTAGRAM_HOSTS)


def parse_link(url: object) -> InstagramLink | None:
    """`url` → a validated `InstagramLink`, or `None` when anything about it
    is outside the rules in the module docstring. Unsupported shapes (an
    unknown path, the explore page, a hashtag) are `None` too."""
    split = _split(url)
    if split is None:
        return None
    parts, segments = split
    kind = _shape(segments)
    if kind is None or not _origin_ok(parts):
        return None
    if kind in ("reel", "post"):
        code = segments[1]
        return InstagramLink(kind, code) if SHORTCODE_RE.fullmatch(code) else None
    if kind == "story":
        # `/stories/<user>/<pk>/` names one frame; `/stories/<user>/` (a
        # story-ring share) names the account's whole current story. Both
        # read the same thing, the current story, under the same checks.
        user = segments[1]
        pk = segments[2] if len(segments) == 3 else ""
        if user.lower() in _NOT_A_STORY_OWNER:
            return None
        if is_handle(user) and (not pk or STORY_PK_RE.fullmatch(pk)):
            return InstagramLink("story", user, pk)
        return None
    user = segments[0]
    return InstagramLink("profile", user) if is_handle(user) else None


_SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def shortcode_of(media_pk: str) -> str | None:
    """The shortcode a decimal media id is written as, or None for anything else."""
    if not (media_pk.isascii() and media_pk.isdecimal()):
        return None
    n, code = int(media_pk), ""
    if not 0 < n < 1 << 64:
        return None
    while n:
        n, digit = divmod(n, 64)
        code = _SHORTCODE_ALPHABET[digit] + code
    return code


_SHORTENER_AND_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {
        "bit.ly",
        "buff.ly",
        "goo.gl",
        "ig.me",
        "instagr.am",
        "is.gd",
        "l.instagram.com",
        "linktr.ee",
        "ow.ly",
        "rb.gy",
        "t.co",
        "tinyurl.com",
    }
)
_REDIRECT_KEYS = frozenset({"u", "url", "redirect", "next", "target"})
#: One link and nothing after it. `urlsplit` would take a following sentence as the query.
_ONE_URL_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#@!$&*+=%\[\]-]+", re.IGNORECASE)


def is_shortened_or_redirect(url: str) -> bool:
    """Reject known shortener/redirect hosts and redirect-carrying query strings."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        keys = {key.lower() for key, _ in parse_qsl(parts.query, keep_blank_values=True)}
    except ValueError:
        return True
    return host in _SHORTENER_AND_REDIRECT_HOSTS or bool(keys & _REDIRECT_KEYS)


def instagram_post_code(text: str) -> str | None:
    """The shortcode when the text is one canonical post or reel link and nothing else."""
    if not _ONE_URL_RE.fullmatch(text) or is_shortened_or_redirect(text):
        return None
    parsed = parse_link(text)
    return parsed.key if parsed is not None and parsed.kind in ("post", "reel") else None


def instagram_handle_in(text: str) -> str | None:
    """The casefolded handle when the text is one @handle or profile link and nothing else."""
    if text.startswith("@"):
        return text[1:].casefold() if is_handle(text[1:]) else None
    if not _ONE_URL_RE.fullmatch(text) or is_shortened_or_redirect(text):
        return None
    parsed = parse_link(text)
    return parsed.key.casefold() if parsed is not None and parsed.kind == "profile" else None


def _canonical_media_url(
    url: str,
) -> tuple[str, str, int | None, str, tuple[tuple[str, str], ...]] | None:
    """Canonical identity of a media URL with fragments dropped and origin/path/query normalized."""
    raw = url.strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".").lower()
    if not scheme or not host:
        return None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    raw_path = re.sub(r"/+", "/", unquote(parts.path) or "/")
    norm_path = posixpath.normpath(raw_path)
    if raw_path.endswith("/") and norm_path != "/":
        norm_path += "/"
    query = tuple(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return (scheme, host, port, norm_path, query)


def matches_story_url(url: str, story_urls: Collection[str]) -> bool:
    """True when a media URL refers to any recorded story frame under equivalent spellings."""
    if not url or not story_urls:
        return False
    raw = url.strip()
    if raw in story_urls:
        return True
    target = _canonical_media_url(raw)
    if target is None:
        return False
    t_base, t_query = target[:4], set(target[4])
    for recorded in story_urls:
        rec = _canonical_media_url(recorded)
        if rec is not None and rec[:4] == t_base and set(rec[4]) <= t_query:
            return True
    return False
