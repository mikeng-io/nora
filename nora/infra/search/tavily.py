"""Tavily fetches pages on its own servers. Omit country because Hong Kong causes a 422. Wrap
outside text as untrusted and cap snippets because each later model request carries them again.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from nora.domain.connections import NoOutsideKeyError, OutsideKey, key_now

from ._http import POST_FAILED, post_json
from ._shared import (
    UNAVAILABLE_FETCH,
    UNAVAILABLE_SEARCH,
    clamp_chars,
    image_links,
    wrap,
)

log = logging.getLogger("nora.search")

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TAVILY_EXTRACT_URL = "https://api.tavily.com/extract"


class TavilySearchProvider:
    """Construct the search and extraction adapter only with enabled service and credentials."""

    def __init__(
        self,
        *,
        api_key: OutsideKey,
        url: str = TAVILY_SEARCH_URL,
        max_results: int = 5,
        search_depth: str = "basic",
        content_max_chars: int = 1500,
        timeout_seconds: float = 12.0,
        extract_url: str = TAVILY_EXTRACT_URL,
        extract_depth: str = "basic",
        extract_max_chars: int = 3000,
        min_score: float = 0.1,
    ) -> None:
        self._api_key = api_key
        self._url = url
        self._max_results = max_results
        self._search_depth = search_depth
        self._content_max_chars = content_max_chars
        self._timeout_seconds = timeout_seconds
        self._extract_url = extract_url
        self._extract_depth = extract_depth
        self._extract_max_chars = extract_max_chars
        self._min_score = min_score

    async def search(self, *, query: str) -> dict[str, Any]:
        """Return bounded ranked snippets. Only a successful empty search establishes no matches."""
        try:
            return await self._search(query)
        except NoOutsideKeyError:
            return dict(UNAVAILABLE_SEARCH)
        except Exception:
            # Preserve the turn by reporting unexpected search errors as unavailable.
            log.exception("tavily search failed")
            return dict(UNAVAILABLE_SEARCH)

    async def _search(self, query: str) -> dict[str, Any]:
        body = {
            "query": query,
            "max_results": self._max_results,
            "search_depth": self._search_depth,
            "include_answer": False,          # Nora authors the reply, not Tavily
            "include_raw_content": False,     # the snippet is enough; full pages bloat
        }
        payload: Any = await post_json(
            self._url, body,
            headers={"Authorization": f"Bearer {await key_now(self._api_key)}"},
            timeout_seconds=self._timeout_seconds, log=log, label="tavily",
        )
        if payload is POST_FAILED:
            return dict(UNAVAILABLE_SEARCH)
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results:
            return {"status": "nothing_found", "results": []}
        wrapped: list[dict[str, Any]] = []
        for item in results[: self._max_results]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "")
            if not url:
                continue
            # Reject missing and nonfinite scores explicitly because NaN compares below no
            # threshold. A below-floor result is dropped: junk is worse than an honest miss.
            score = item.get("score")
            if self._min_score > 0.0:
                if not isinstance(score, (int, float)) or math.isnan(score):
                    continue
                if score < self._min_score:
                    continue
            title = str(item.get("title") or "")
            content = str(item.get("content") or "")
            body_text = f"{title}\n{content}".strip() if title else content
            clamped, truncated = clamp_chars(body_text, self._content_max_chars)
            # Title + snippet are page-controlled → the whole body is wrapped
            # `fetched_page` with the source URL as provenance. The URL rides PLAIN
            # beside it so the model can cite it in the reply.
            wrapped.append({
                "url": url,
                "content": wrap("fetched_page", url, clamped),
                "truncated": truncated,
            })
        if not wrapped:
            return {"status": "nothing_found", "results": []}
        return {"status": "ok", "results": wrapped}

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]:
        """Return bounded raw text for storage. Wrap each served slice separately so untrusted
        text remains contained.
        """
        try:
            return await self._fetch(url, max_chars)
        except NoOutsideKeyError:
            return dict(UNAVAILABLE_FETCH)
        except Exception:
            # Preserve the turn by reporting unexpected extraction errors as unavailable.
            log.exception("tavily extract failed")
            return dict(UNAVAILABLE_FETCH)

    async def _fetch(self, url: str, max_chars: int | None) -> dict[str, Any]:
        body = {
            "urls": [url],
            "extract_depth": self._extract_depth,
            "format": "markdown",
            "include_images": True,           # links only, for `media_fetch`
        }
        payload: Any = await post_json(
            self._extract_url, body,
            headers={"Authorization": f"Bearer {await key_now(self._api_key)}"},
            timeout_seconds=self._timeout_seconds, log=log,
            label="tavily extract",
        )
        if payload is POST_FAILED:
            return dict(UNAVAILABLE_FETCH)
        # Require both results and failed_results because a malformed success response cannot
        # prove a page is empty.
        if not isinstance(payload, dict):
            log.warning("tavily extract returned a non-object envelope")
            return dict(UNAVAILABLE_FETCH)
        results = payload.get("results")
        failed = payload.get("failed_results")
        if not isinstance(results, list) or not isinstance(failed, list):
            log.warning("tavily extract envelope missing results/failed_results")
            return dict(UNAVAILABLE_FETCH)
        if not results:
            # The url landed in `failed_results` (a dead/blocked page) or in
            # neither list — both are Tavily's own miss, not a call failure.
            return {"status": "nothing_found"}
        item = results[0]
        if not isinstance(item, dict):
            return {"status": "nothing_found"}
        raw_content = str(item.get("raw_content") or "")
        if not raw_content:
            return {"status": "nothing_found"}
        cap = max_chars if max_chars is not None else self._extract_max_chars
        clamped, truncated = clamp_chars(raw_content, cap)
        # Use text for unwrapped page storage because Strands treats status plus content as an
        # already formatted response.
        out: dict[str, Any] = {
            "status": "ok",
            "url": url,
            "text": clamped,
            "truncated": truncated,
        }
        if images := image_links(item.get("images")):
            out["images"] = images
        return out
