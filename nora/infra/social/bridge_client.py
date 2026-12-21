"""Read through the host bridge. Bound outside content because later model calls repeat the tool
result.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import aiohttp

from ...domain.blocks import wrap_outside_text
from ...domain.ports import SocialProvider

# One copy of every non-read payload — and of the text clamp — shared with the
# router and the Instagram client; see `results.py` for why neither the wording
# nor the bound may be local to one implementation.
from .results import NOTHING_FOUND as _NOTHING_FOUND
from .results import UNAVAILABLE as _UNAVAILABLE
from .results import clamp_chars as _clamp_chars

log = logging.getLogger("nora.social")


class OpenCliBridgeClient(SocialProvider):
    """Use the host's read-only bridge only when social access is enabled. An unwired client
    cannot establish an empty result.
    """

    def __init__(
        self,
        *,
        bridge_url: str = "http://127.0.0.1:19826",
        timeout_seconds: float = 90.0,
        content_max_chars: int = 4000,
    ) -> None:
        self._bridge_url = bridge_url
        self._timeout_seconds = timeout_seconds
        self._content_max_chars = content_max_chars

    async def read(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]:
        """Return bounded, wrapped data on success. Distinguish an empty completed read from a
        bridge failure.
        """
        try:
            return await self._read(platform=platform, what=what, target=target, limit=limit)
        except Exception:
            # Map unexpected bridge errors to unavailable so the turn can continue.
            log.exception("social bridge read failed")
            return dict(_UNAVAILABLE)

    async def read_items(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]:
        """The read's items as the bridge listed them, for code that compares fields; never
        rendered, so never handed to a model."""
        try:
            payload = await self._envelope(platform=platform, what=what, target=target, limit=limit)
        except Exception:
            log.exception("social bridge read failed")
            return dict(_UNAVAILABLE)
        if payload.get("status") != "ok":
            return payload
        data = payload["data"]
        return {"status": "ok", "items": [
            item for item in (data if isinstance(data, list) else [data]) if isinstance(item, dict)
        ]}

    async def _read(self, *, platform: str, what: str, target: str, limit: int) -> dict[str, Any]:
        payload = await self._envelope(platform=platform, what=what, target=target, limit=limit)
        if payload.get("status") != "ok":
            return payload
        content = _render_text(payload["data"])
        if not content.strip():
            # Treat a successful response without any readable fields as empty.
            return dict(_NOTHING_FOUND)
        clamped, truncated = _clamp_chars(content, self._content_max_chars)
        url = payload.get("source_url")
        url = str(url) if url else None
        # Wrap outside text separately from its citation URL. Use text because Strands reserves
        # content for formatted results.
        out: dict[str, Any] = {
            "status": "ok",
            "text": wrap_outside_text(
                "social_post", url or f"{platform} {what}", clamped,
            ),
            "truncated": truncated,
        }
        if url is not None:
            out["url"] = url
        return out

    async def _envelope(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]:
        """The bridge's checked `ok` envelope, or the status payload of a read that has none."""
        body = {"platform": platform, "what": what, "target": target, "limit": limit}
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.post(f"{self._bridge_url}/read", json=body) as response,
        ):
            text = await response.text()
            if response.status != 200:
                # A 400 is the bridge REFUSING the pair (its allowlist is
                # narrower than the tool's, or drift between the two) — a
                # wiring gap, not «nothing there». 5xx the same.
                log.warning("social bridge answered %s", response.status)
                return dict(_UNAVAILABLE)
        try:
            payload: Any = json.loads(text)
        except ValueError:
            log.warning("social bridge did not return JSON")
            return dict(_UNAVAILABLE)
        if not isinstance(payload, dict):
            log.warning("social bridge returned a non-object envelope")
            return dict(_UNAVAILABLE)
        status = payload.get("status")
        if status not in ("ok", "nothing_found", "unavailable"):
            # Reject unknown statuses because a changed envelope cannot support a verdict.
            log.warning("social bridge returned an unknown status: %r", status)
            return dict(_UNAVAILABLE)
        if status != "ok":
            # Generate status notes locally because the bridge can supply untrusted text.
            return dict(_NOTHING_FOUND if status == "nothing_found" else _UNAVAILABLE)
        if "data" not in payload:
            log.warning("social bridge ok envelope carries no data")
            return dict(_UNAVAILABLE)
        return payload


def _render_text(data: Any) -> str:
    """Render before clipping so item boundaries survive instead of JSON fragments."""
    items = data if isinstance(data, list) else [data]
    parts = []
    for item in items:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        parts.append(_render_item(item))
    return "\n\n".join(p for p in parts if p)


def _text(value: Any) -> str:
    """Use an empty string for missing or nontext fields so incomplete profiles still render."""
    return value.strip() if isinstance(value, str) else ""


def _render_item(item: dict[str, Any]) -> str:
    """Render recognized fields tolerantly because profile and post shapes differ."""
    handle = item.get("author") or item.get("screen_name")
    name = item.get("name")
    if handle and name and name != handle:
        head = f"{handle} ({name})"
    elif handle:
        head = str(handle)
    elif name:
        head = str(name)
    else:
        head = ""
    if item.get("verified"):
        head = f"{head} ✓" if head else "verified"
    # LinkedIn: a role row is «title at company, dates»; a profile or a
    # search hit carries a `headline`. Plain strings only: a key LinkedIn
    # leaves empty renders nothing.
    role = _text(item.get("title"))
    if role and _text(item.get("company")):
        role = f"{role} at {_text(item.get('company'))}"
    if role and _text(item.get("date_range")):
        role = f"{role}, {_text(item.get('date_range'))}"
    headline = _text(item.get("headline"))
    body = (
        _text(item.get("text")) or _text(item.get("bio")) or _text(item.get("body"))
        or _text(item.get("about")) or _text(item.get("description"))
    )
    # Labelled one-line facts (a company page's card, a profile's sections).
    facts = [
        f"{label}: {_text(item.get(key))}"
        for label, key in (
            ("industry", "industry"), ("size", "size"),
            ("headquarters", "headquarters"), ("founded", "founded"),
            ("website", "website"), ("specialties", "specialties"),
            ("experience", "experience"), ("education", "education"),
            ("featured", "featured"),
        )
        if _text(item.get(key))
    ]
    stats = [
        f"{item[key]} {label}"
        for label, key in (
            ("likes", "likes"), ("retweets", "retweets"), ("replies", "replies"),
            ("views", "views"), ("followers", "followers"),
            ("following", "following"), ("tweets", "tweets"),
            ("reactions", "reactions"), ("comments", "comments"),
            ("reposts", "reposts"),
        )
        if isinstance(item.get(key), int) and not isinstance(item.get(key), bool)
    ]
    # OpenCLI reports 0 impressions on any post that is not the viewer's own,
    # so a zero says nothing and is dropped.
    if isinstance(item.get("impressions"), int) and item["impressions"] > 0:
        stats.append(f"{item['impressions']} impressions")
    if item.get("location"):
        stats.append(f"📍 {item['location']}")
    if item.get("created_at"):
        stats.append(str(item["created_at"]))
    if _text(item.get("posted_at")):
        stats.append(_text(item.get("posted_at")))
    lines = [line for line in (head, role, headline, body, *facts) if line]
    if stats:
        lines.append(" · ".join(stats))
    # Retain the profile URL for follow-up reads. Skip raw_text because it duplicates unbounded
    # content.
    for key in ("url",) if role else ("url", "profile_url"):
        if _text(item.get(key)):
            lines.append(_text(item.get(key)))
            break
    media_urls = item.get("media_urls") or []
    if isinstance(media_urls, str):
        # LinkedIn returns one string, not a list.
        media_urls = [u for u in re.split(r"[\s,]+", media_urls) if u.startswith("http")]
    posters = item.get("media_posters") or []
    if isinstance(media_urls, list) and media_urls:
        # Match media_fetch markers so the reader can reuse the exact returned media URL.
        is_video = bool(posters) and isinstance(posters, list)
        for mu in media_urls[:3]:
            lines.append(f"[video {mu}]" if is_video else f"[image {mu}]")
        if is_video and posters:
            lines.append(f"[poster {posters[0]}]")
    qt = item.get("quoted_tweet")
    if isinstance(qt, dict) and qt.get("text"):
        # The quoted post is often the substance (a claim the author is
        # replying to), so one compact line of it rides along.
        qt_text = str(qt.get("text"))
        qt_head = f"quoted @{qt.get('author')}" if qt.get("author") else "quoted"
        lines.append(f"[{qt_head}: {qt_text[:200]}]")
    return "\n".join(lines)
