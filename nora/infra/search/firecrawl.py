"""Scrape through Nora's own Firecrawl, whose only route to the web is the egress gateway, so a
model-chosen URL is never requested from Nora's own network.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from ._http import POST_FAILED, post_json
from ._shared import UNAVAILABLE_FETCH, clamp_chars, image_links

log = logging.getLogger("nora.search")

# The codes by which the scraper reports its own failure. Any other code is about the
# destination, and on HTTPS that is all a gateway refusal or failure looks like.
_OWN_FAILURES = {
    "UNKNOWN_ERROR": "error", "SCRAPE_TIMEOUT": "timeout", "CONCURRENCY_QUEUE_TIMEOUT": "timeout",
}
# The page status Firecrawl gives a destination the gateway refused over HTTP.
_GATEWAY_REFUSED = 597


def _unanswered(reason: str) -> dict[str, Any]:
    """The scraper could not answer, so the next backend may be asked."""
    return {**UNAVAILABLE_FETCH, "reason": reason}


def _about_the_destination() -> dict[str, Any]:
    """The page was not read, and no other backend is told its address."""
    return {**UNAVAILABLE_FETCH, "final": True}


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
        """Return bounded raw page text. An `unavailable` carries `final` when it is about the
        destination, else the `reason` the scraper could not answer.
        """
        try:
            return await self._fetch(url, max_chars)
        except TimeoutError:
            log.warning("firecrawl did not answer in time")
            return _unanswered("timeout")
        except aiohttp.ClientConnectionError:
            log.warning("firecrawl is unreachable")
            return _unanswered("unreachable")
        except Exception:
            log.exception("firecrawl scrape failed")
            return _unanswered("error")

    async def _fetch(self, url: str, max_chars: int | None) -> dict[str, Any]:
        body = {
            "url": url,
            "formats": ["markdown", "images"],   # image links only, for `media_fetch`
            "timeout": int((self._timeout_seconds - 2) * 1000),
        }
        payload: Any = await post_json(
            self._url, body, headers={}, timeout_seconds=self._timeout_seconds,
            log=log, label="firecrawl", accept=(200, 400, 403, 408, 500),
        )
        if payload is POST_FAILED or not isinstance(payload, dict):
            return _unanswered("error")
        if payload.get("success") is not True:
            if "private, loopback, or reserved" in str(payload.get("error") or ""):
                return {"status": "nothing_found"}
            code = str(payload.get("code") or "")
            log.warning("firecrawl could not scrape: %s", code)
            if not code or code in _OWN_FAILURES:
                return _unanswered(_OWN_FAILURES.get(code, "error"))
            return _about_the_destination()
        data = payload.get("data")
        metadata = data.get("metadata") if isinstance(data, dict) else None
        status = metadata.get("statusCode") if isinstance(metadata, dict) else None
        if not isinstance(data, dict) or not isinstance(status, int):
            log.warning("firecrawl envelope missing data/metadata.statusCode")
            return _unanswered("error")
        if status == _GATEWAY_REFUSED:
            return {"status": "nothing_found"}
        if status >= 500:   # the page's own, or the gateway failing to reach it
            return _about_the_destination()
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
