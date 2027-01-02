"""Interpret absence per Instagram route because profiles use 404 and stories use a found flag.
The bridge has no post-list route, so report unavailable without calling it. Read only listed
fields into views to keep new bridge identifiers out of model results. A view of None signals
unavailable.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeGuard
from zoneinfo import ZoneInfo

import aiohttp

from ...domain.instagram_links import SHORTCODE_RE, is_handle
from ...domain.ports import SocialProvider, UsernameLookup
from ...domain.values import now_utc
from ..trace_propagation import propagation_headers
from .readings import TurnLook, read_view
from .render import render
from .results import NOTHING_FOUND, UNAVAILABLE, clamp_chars
from .views import (
    AccountView,
    ItemView,
    PostSummary,
    PostsView,
    PostView,
    ProfileSocial,
    ProfileView,
    Result,
    SearchView,
    StoryView,
    View,
)

log = logging.getLogger("nora.social.instagram")

#: Reject unsupported reads as wiring errors before contacting the bridge because the router
#: owns selection.
_SERVES: frozenset[tuple[str, str]] = frozenset({
    ("instagram", "story"),
    ("instagram", "profile"),
    ("instagram", "posts"),
    ("instagram", "search"),
    # One post or reel, by the shortcode of a link a person pasted.
    ("instagram", "post"),
})

#: The post route's own 404: Instagram answered that there is no such post.
#: Nora's sentence, never the bridge's message (`results.py`). It does not
#: say why (deleted, private, never existed).
POST_NOTHING_FOUND: dict[str, Any] = {
    "status": "nothing_found",
    "note": "Instagram found no post at that link. Say you couldn't find it; "
            "don't describe it.",
}

#: The post route's 501: a shortcode the bridge has no mechanism to read yet
#: (longer than 11 characters). A stable fact about the
#: link, not a passing failure, so the note says a retry will not help.
POST_UNSUPPORTED: dict[str, Any] = {
    "status": "unavailable",
    "note": "I can't read that kind of post link yet. Say so plainly; trying "
            "again won't help.",
}

#: Bound account results and match the tool's advertised limit so readers know searches are
#: partial.
SEARCH_MAX_ACCOUNTS = 5

#: A display name's own ceiling, before the wrap. Instagram caps a full name
#: at 30 characters; 64 leaves room without letting one field carry a
#: paragraph of stranger prose.
_FULL_NAME_MAX_CHARS = 64

#: Zero accounts: the search RAN and matched nobody. Nora's sentence, never
#: the bridge's (`results.py`).
SEARCH_NOTHING_FOUND: dict[str, Any] = {
    "status": "nothing_found",
    "note": "Instagram's search matched no account. Say you couldn't find "
            "one; don't guess a handle.",
}

#: Require a positive decimal igid because an unchecked path component could select another
#: route.
_IGID_RE = re.compile(r"[0-9]{1,19}")

#: What an Instagram username may look like. It is rendered into the text the
#: model reads (and a story's author rides the result unwrapped), so it is
#: shape-checked rather than trusted.
_USERNAME_RE = re.compile(r"[A-Za-z0-9._]{1,30}")

#: Map unknown kinds to generic media so upstream vocabulary changes cannot invent specific
#: claims.
_KINDS: frozenset[str] = frozenset({"image", "video"})

#: Bound item counts independently of upstream and caller limits to constrain malformed
#: responses.
_MAX_ITEMS = 20

#: Allow only known story CDNs because returned URLs can direct later media fetches.
_CDN_HOST_SUFFIXES: tuple[str, ...] = (".fbcdn.net", ".cdninstagram.com")



class InstagramSocialClient(SocialProvider):
    """Consume resolved Instagram targets. Keep identity lookup in the router so the bridge
    never chooses a person.
    """

    def __init__(
        self,
        *,
        base_url: str,
        zone: ZoneInfo,
        timeout_seconds: float = 30.0,
        content_max_chars: int = 4000,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._content_max_chars = content_max_chars
        self._clock, self._zone = clock, zone

    async def read(
        self, *, platform: str, what: str, target: str, limit: int,
        look: TurnLook | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Return a validated read, confirmed absence or unavailable. Use only the caller's
        media reader and turn budget for additional inspection.
        """
        try:
            return await self._read(
                platform=platform, what=what, target=target, limit=limit, look=look, cursor=cursor,
            )
        except Exception:
            # The never-raises backstop, identical in posture to the OpenCLI
            # client's: a contract violation degrades to `unavailable` and
            # never propagates into the loop.
            log.exception("instagram social read failed")
            return dict(UNAVAILABLE)

    async def _read(
        self, *, platform: str, what: str, target: str, limit: int,
        look: TurnLook | None, cursor: str | None,
    ) -> dict[str, Any]:
        if (platform, what) not in _SERVES:
            log.warning("instagram social client asked for a row it does not serve")
            return dict(UNAVAILABLE)
        if cursor is not None and what != "posts":
            return dict(UNAVAILABLE)
        if what == "search":
            # A search's target is FREE TEXT a person typed (a `named` input,
            # never resolved), not an igid, so it takes the query path and
            # never the igid shape check below.
            return await self._search(query=target, limit=limit)
        if what == "post":
            # A post's target is the SHORTCODE of a link a person pasted,
            # validated by the tool against the one link parser; checked
            # again here, because it goes into a URL path.
            code = target.strip()
            if not SHORTCODE_RE.fullmatch(code):
                log.warning("instagram social client given a target that is not a shortcode")
                return dict(UNAVAILABLE)
            return await self._post(shortcode=code, look=look)
        # Require an already resolved numeric target because blank or malformed input can change
        # bridge routing.
        igid = target.strip()
        if not _IGID_RE.fullmatch(igid):
            log.warning("instagram social client given a target that is not an igid")
            return dict(UNAVAILABLE)
        if what == "posts":
            return await self._posts(igid=igid, cursor=cursor)
        if what == "story":
            return await self._story(igid=igid, limit=limit, look=look)
        return await self._profile(igid=igid)

    async def _story(self, *, igid: str, limit: int, look: TurnLook | None) -> dict[str, Any]:
        status, payload = await self._get(f"/accounts/{igid}/story")
        if status != 200 or not isinstance(payload, dict):
            # Treat all story request failures as unavailable because this route has no
            # missing-account status.
            code = _error_code(payload) if isinstance(payload, dict) else None
            log.warning("instagram bridge story read answered %s (code=%s)", status, code)
            return dict(UNAVAILABLE)
        found = payload.get("found")
        if found is False:
            # Only an explicit negative proves no visible reel. Generate the note locally
            # because bridge text is untrusted.
            return dict(NOTHING_FOUND)
        if found is not True:
            # No `found` at all, or not a boolean: the body is not the
            # documented shape — a wiring gap, never read as a miss.
            log.warning("instagram bridge story body carried no boolean `found`")
            return dict(UNAVAILABLE)
        view = story_view(payload, limit=limit)
        if view is None:
            # A claimed reel without usable frames means unreadable data because the source
            # reported something present.
            log.warning("instagram bridge found a story with no usable items")
            return dict(UNAVAILABLE)
        return await self._answer(view, look)

    async def _profile(self, *, igid: str) -> dict[str, Any]:
        status, payload = await self._get(f"/accounts/{igid}")
        if status == 404:
            # Check the error code with the 404 because a missing route cannot establish a
            # missing account.
            if isinstance(payload, dict) and _error_code(payload) == "not_found":
                return dict(NOTHING_FOUND)
            log.warning("instagram bridge 404 was not the account route's own")
            return dict(UNAVAILABLE)
        if status != 200 or not isinstance(payload, dict):
            return dict(UNAVAILABLE)
        view = profile_view(payload)
        if view is None:
            # A 200 with no usable identity in it is a wiring gap, not an
            # account: the handler always names the account it read.
            log.warning("instagram bridge profile body carried no usable username")
            return dict(UNAVAILABLE)
        # A profile reads no media: it is rendered, never looked at.
        return await self._answer(view, None)

    async def _posts(self, *, igid: str, cursor: str | None) -> dict[str, Any]:
        """Keep bridge cursors internal until replaced with subject-bound turn references."""
        if cursor is not None and (not cursor or len(cursor) > 4096
                                   or any(ord(c) < 32 for c in cursor)):
            return dict(UNAVAILABLE)
        query = "?" + urllib.parse.urlencode({"after": cursor}) if cursor else ""
        status, payload = await self._get(f"/accounts/{igid}/items{query}")
        if status != 200 or not isinstance(payload, dict):
            return dict(UNAVAILABLE)
        raw, after = payload.get("items"), payload.get("next_cursor")
        if not isinstance(raw, list) or len(raw) > 12 or not (
            after is None or (isinstance(after, str) and 0 < len(after) <= 4096
            and not any(ord(c) < 32 for c in after))
        ):
            return dict(UNAVAILABLE)
        posts = []
        for row in raw:
            if not isinstance(row, dict):
                return dict(UNAVAILABLE)
            code, kind, taken = row.get("code"), row.get("kind"), row.get("taken_at")
            if not isinstance(code, str) or not SHORTCODE_RE.fullmatch(code) \
                    or kind not in ("post", "reel") or not isinstance(taken, int) \
                    or isinstance(taken, bool) or taken <= 0:
                return dict(UNAVAILABLE)
            caption = row.get("caption")
            posts.append(PostSummary(
                link=f"https://www.instagram.com/{'reel' if kind == 'reel' else 'p'}/{code}/",
                kind=kind, taken_at=taken,
                caption=caption if isinstance(caption, str) else None,
                collab=row.get("collab") is True,
            ))
        if not posts and after is None:
            return {"status": "nothing_found", "note": "The account's post list ended."}
        out = render(Result("ok", view=PostsView(tuple(posts))), max_chars=self._content_max_chars,
                     zone=self._zone, now=int(self._clock().timestamp()))
        out["next_cursor"] = after
        return out

    async def _search(self, *, query: str, limit: int) -> dict[str, Any]:
        """Preserve search order and reject malformed envelopes as unavailable."""
        path = "/accounts?" + urllib.parse.urlencode({"query": query})
        status, payload = await self._get(path)
        if status != 200 or not isinstance(payload, dict):
            return dict(UNAVAILABLE)
        raw = payload.get("items")
        if not isinstance(raw, list):
            # No list at all is not the documented shape: a wiring gap, never
            # read as «matched nobody».
            log.warning("instagram bridge search body carried no `items` list")
            return dict(UNAVAILABLE)
        if not raw:
            # The ONLY path to `nothing_found`: the search ran and the bridge
            # said, in its own documented shape, that it matched nobody.
            return dict(SEARCH_NOTHING_FOUND)
        view = search_view(raw, limit=limit)
        if view is None:
            # Items came back and none was usable: our failure to read a
            # body, not a fact about who exists on Instagram.
            log.warning("instagram bridge search returned no usable account")
            return dict(UNAVAILABLE)
        # A search reads no media: it is rendered, never looked at.
        return await self._answer(view, None)

    async def igid_for_username(self, *, username: str) -> UsernameLookup:
        """`GET /accounts?username=` → the igid of the ONE account whose
        username is exactly `username` (`InstagramAccountLookup`). NEVER
        raises; everything it cannot answer is `unavailable`."""
        try:
            return await self._lookup(username)
        except Exception:
            log.exception("instagram username lookup failed")
            return UsernameLookup("unavailable")

    async def _lookup(self, username: str) -> UsernameLookup:
        """Require one exact handle because the first search hit can name someone else."""
        wanted = username.strip().lstrip("@")
        if not is_handle(wanted):
            # The tool checks the handle first; one that is not a handle here
            # is a wiring gap, and it is not sent.
            log.warning("instagram username lookup given a string that is not a handle")
            return UsernameLookup("unavailable")
        path = "/accounts?" + urllib.parse.urlencode({"username": wanted})
        status, payload = await self._get(path)
        if status != 200 or not isinstance(payload, dict):
            return UsernameLookup("unavailable")
        raw = payload.get("items")
        if not isinstance(raw, list):
            log.warning("instagram bridge username lookup carried no `items` list")
            return UsernameLookup("unavailable")
        if not raw:
            return UsernameLookup("none")
        exact = [
            row for row in raw
            if isinstance(row, dict)
            and (name := _username(row.get("username"))) is not None
            and name.lower() == wanted.lower()
        ]
        if len(exact) != 1:
            log.warning("instagram bridge username lookup did not answer one exact match")
            return UsernameLookup("unavailable")
        igid = exact[0].get("igid")
        if not isinstance(igid, str) or not _IGID_RE.fullmatch(igid):
            log.warning("instagram bridge username lookup answered no usable igid")
            return UsernameLookup("unavailable")
        return UsernameLookup("found", igid)

    async def _post(self, *, shortcode: str, look: TurnLook | None) -> dict[str, Any]:
        """Keep CDN items in post order and put the caption last so truncation cuts it first."""
        status, payload = await self._get(f"/posts/{shortcode}")
        if status == 404:
            if isinstance(payload, dict) and _error_code(payload) == "not_found":
                return dict(POST_NOTHING_FOUND)
            log.warning("instagram bridge 404 was not the post route's own")
            return dict(UNAVAILABLE)
        if status == 501 and isinstance(payload, dict) and _error_code(payload) == "unsupported":
            return dict(POST_UNSUPPORTED)
        if status != 200 or not isinstance(payload, dict):
            return dict(UNAVAILABLE)
        view = post_view(payload)
        if view is None:
            log.warning("instagram bridge post carried no usable item")
            return dict(UNAVAILABLE)
        return await self._answer(view, look)

    async def _answer(self, view: View, look: TurnLook | None) -> dict[str, Any]:
        """Inspect media per item only for posts and stories, then render the validated view."""
        if look is not None and isinstance(view, (PostView, StoryView)):
            view = await read_view(view, look)
        return render(
            Result("ok", view=view), max_chars=self._content_max_chars,
            frame_code=look.frame_code if look is not None else None,
            zone=self._zone, now=int(self._clock().timestamp()),
        )

    async def _get(self, path: str) -> tuple[int, Any]:
        """Parse error bodies too because route and account failures can both return 404."""
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(f"{self._base_url}{path}", headers=propagation_headers()) as response,
        ):
            status = response.status
            text = await response.text()
        if status != 200:
            # The route, not the igid: a person's identifier stays out of
            # this log line (the bridge logs it on its own host).
            log.warning("instagram bridge answered %s", status)
        try:
            return status, json.loads(text)
        except ValueError:
            if status == 200:
                log.warning("instagram bridge did not return JSON")
            return status, None





def story_view(payload: dict[str, Any], *, limit: int) -> StoryView | None:
    """The story route's `found: true` body → a `StoryView` of at most
    `limit` frames, or `None` when no frame is usable."""
    frames = _items(payload.get("items"), limit=limit)
    if not frames:
        return None
    # The reel's `expiring_at` bounds the whole set; it is named
    # `expires_at` in the result, beside the note that refers to it.
    expires_at = _as_int(payload.get("expiring_at"))
    return StoryView(
        author=_username(payload.get("username")),
        expires_at=expires_at,
        items=tuple(frames),
    )


def post_view(payload: dict[str, Any]) -> PostView | None:
    """The post route's 200 body → a `PostView`, every item in the bridge's
    order, or `None` when no item is usable. The shortcode the bridge echoes
    is not read."""
    items, more = _post_items(payload.get("items"))
    if not items:
        return None
    return PostView(
        author=_username(payload.get("author")),
        caption=_one_line(payload.get("caption")),
        taken_at=_as_int(payload.get("taken_at")),
        items=tuple(items),
        more=more,
    )


def profile_view(body: dict[str, Any]) -> ProfileView | None:
    """Require both a successful secondary call and usable data before reporting profile details
    as known.
    """
    username = _username(body.get("username"))
    if username is None:
        return None
    full_name = body.get("full_name")
    social = body.get("social") if body.get("social_available") is True else None
    if not isinstance(social, dict) or not social:
        social = None
    return ProfileView(
        username=username,
        full_name=full_name.strip() if isinstance(full_name, str) and full_name.strip() else None,
        following=_bool(body.get("following")),
        has_story=_bool(body.get("has_story")),
        social=None if social is None else ProfileSocial(
            followed_by=_bool(social.get("followed_by")),
            is_private=_bool(social.get("is_private")),
            follower_count=_count(social.get("follower_count")),
            following_count=_count(social.get("following_count")),
            media_count=_count(social.get("media_count")),
            clips_count=_count(social.get("total_clips_count")),
            biography=_bio(social.get("biography")),
        ),
    )


def search_view(raw: list[Any], *, limit: int) -> SearchView | None:
    """The search body's `items` → at most `SEARCH_MAX_ACCOUNTS` accounts in
    the bridge's order, or `None` when none is usable."""
    accounts = _accounts(raw)
    if not accounts:
        return None
    cap = max(1, min(_cap(limit), SEARCH_MAX_ACCOUNTS))
    # The bridge's order, kept: it is Instagram's ranking, and the note
    # tells the model the first is not always the one.
    shown = accounts[:cap]
    return SearchView(accounts=tuple(shown), truncated=len(accounts) > cap)


def _accounts(raw: list[Any]) -> list[AccountView]:
    """Omit platform ids and trust only literal true for verification."""
    out: list[AccountView] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        username = _username(row.get("username"))
        if username is None:
            continue
        name = _one_line(row.get("full_name"))
        if name is not None:
            name, _clamped = clamp_chars(name, _FULL_NAME_MAX_CHARS)
        out.append(AccountView(
            username=username, is_verified=row.get("is_verified") is True, full_name=name,
        ))
    return out


def _error_code(payload: dict[str, Any]) -> str | None:
    """Use the error code to identify handler replies without exposing remote messages."""
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def _post_items(raw: Any) -> tuple[list[ItemView], bool]:
    """Cap items in source order and report overflow so omissions remain visible."""
    if not isinstance(raw, list):
        return [], False
    out: list[ItemView] = []
    more = False
    for row in raw:
        if not isinstance(row, dict) or not _is_cdn_url(row.get("url")):
            continue
        if len(out) >= _MAX_ITEMS:
            more = True
            break
        kind = row.get("kind")
        duration = row.get("duration_seconds")
        out.append(ItemView(
            kind=kind if kind in _KINDS else "media",
            url=row["url"],
            duration_seconds=duration if (
                not isinstance(duration, bool) and isinstance(duration, (int, float))
                and duration >= 0
            ) else None,
        ))
    return out, more


def _bool(value: Any) -> bool | None:
    """A bool, or `None` for anything else (left out, not guessed)."""
    return value if isinstance(value, bool) else None


def _bio(value: Any) -> str | None:
    """Preserve biography line breaks and return None for an empty bio."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _count(value: Any) -> int | None:
    """Reject booleans because Python would otherwise count True as one follower."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _items(raw: Any, *, limit: int) -> list[ItemView]:
    """Bound frames and validate each field because new bridge data cannot be trusted implicitly."""
    if not isinstance(raw, list):
        return []
    cap = _cap(limit)
    out: list[ItemView] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        url = row.get("url")
        # Require HTTPS and a recognized CDN because the next request can originate on Nora's
        # network.
        if not _is_cdn_url(url):
            continue
        # Omit the frame id because it can embed the owner's private account identifier.
        kind = row.get("kind")
        out.append(ItemView(
            kind=kind if kind in _KINDS else "media",
            url=url,
            # Include frame time because a question about today requires evidence of when it was
            # posted.
            taken_at=_as_int(row.get("taken_at")),
            caption=_one_line(row.get("caption")),
            alt_text=_one_line(row.get("alt_text")),
        ))
        if len(out) >= cap:
            break
    return out


def _cap(limit: Any) -> int:
    """Treat nonpositive limits as one and cap the result at the carousel bound."""
    try:
        return max(1, min(int(limit), _MAX_ITEMS))
    except (TypeError, ValueError):
        return 1


def _is_cdn_url(value: Any) -> TypeGuard[str]:
    """Check the parsed hostname because a trusted substring can appear on another host."""
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    try:
        host = (urllib.parse.urlsplit(value).hostname or "").lower()
    except ValueError:
        return False
    return any(host == suffix[1:] or host.endswith(suffix) for suffix in _CDN_HOST_SUFFIXES)


def _one_line(value: Any) -> str | None:
    """Drop nonstrings because stringifying nested structures can expose private fields."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text or None


def _username(value: Any) -> str | None:
    """An Instagram handle, or `None` for anything that is not one."""
    if isinstance(value, str) and _USERNAME_RE.fullmatch(value):
        return value
    return None


def _as_int(value: Any) -> int | None:
    """Reject booleans because converting True would invent an epoch timestamp."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
