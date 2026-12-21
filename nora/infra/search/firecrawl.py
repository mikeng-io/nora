"""Scrape through Nora's own Firecrawl, whose only route to the web is the egress gateway, so a
model-chosen URL is never requested from Nora's own network.
"""

from __future__ import annotations

import logging
from typing import Any

from ._http import POST_FAILED, post_json
from ._shared import UNAVAILABLE_FETCH, clamp_chars, image_links

log = logging.getLogger("nora.search")

# Firecrawl reports what its own proxy could not do as a page status of 590 and up.
# 597 is the gateway refusing the destination; the others mean the page was not reached.
_PROXY_FAILURE = 590
_GATEWAY_REFUSED = 597


class FirecrawlFetcher:
    """`web_fetch`'s self-hosted backend. It needs no key and serves no search."""

    def __init__(
        self,
        *,
        url: str,
        timeout_seconds: float = 20.0,
        extract_max_chars: int = 3000,
    ) -> None:
        self._url = url.rstrip("/") + "/v2/scrape"
        self._timeout_seconds = timeout_seconds
        self._extract_max_chars = extract_max_chars

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]:
        """Return bounded raw page text. `final` marks an `unavailable` that is the page's own
        answer, which no other backend is asked about.
        """
        try:
            return await self._fetch(url, max_chars)
        except Exception:
            log.exception("firecrawl scrape failed")
            return dict(UNAVAILABLE_FETCH)

    async def _fetch(self, url: str, max_chars: int | None) -> dict[str, Any]:
        body = {
            "url": url,
            "formats": ["markdown", "images"],   # image links only, for `media_fetch`
            "timeout": int((self._timeout_seconds - 2) * 1000),
        }
        payload: Any = await post_json(
            self._url, body, headers={}, timeout_seconds=self._timeout_seconds,
            log=log, label="firecrawl", accept=(200, 400),
        )
        if payload is POST_FAILED or not isinstance(payload, dict):
            return dict(UNAVAILABLE_FETCH)
        if payload.get("success") is not True:
            # A private or loopback address is a refusal, never a reason to ask elsewhere.
            if "private, loopback, or reserved" in str(payload.get("error") or ""):
                return {"status": "nothing_found"}
            log.warning("firecrawl could not scrape: %s", payload.get("code"))
            return dict(UNAVAILABLE_FETCH)
        data = payload.get("data")
        metadata = data.get("metadata") if isinstance(data, dict) else None
        status = metadata.get("statusCode") if isinstance(metadata, dict) else None
        if not isinstance(data, dict) or not isinstance(status, int):
            log.warning("firecrawl envelope missing data/metadata.statusCode")
            return dict(UNAVAILABLE_FETCH)
        if status == _GATEWAY_REFUSED:
            return {"status": "nothing_found"}
        if status >= _PROXY_FAILURE:
            log.warning("firecrawl could not reach the page through its proxy: %s", status)
            return dict(UNAVAILABLE_FETCH)
        if status >= 500:
            return {**UNAVAILABLE_FETCH, "final": True}
        text = str(data.get("markdown") or "")
        if status >= 400 or not text.strip():
            return {"status": "nothing_found"}
        cap = max_chars if max_chars is not None else self._extract_max_chars
        clamped, truncated = clamp_chars(text, cap)
        out: dict[str, Any] = {
            "status": "ok",
            "url": url,
            "text": clamped,
            "truncated": truncated,
        }
        if images := image_links(data.get("images")):
            out["images"] = images
        return out
