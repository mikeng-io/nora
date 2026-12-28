"""Search and extract through Exa. Preserve provider ranking because Exa supplies no comparable
relevance score for a local threshold.
"""

from __future__ import annotations

import logging
from typing import Any

from nora.domain.connections import NoOutsideKeyError, OutsideKey, key_now

from ._http import POST_FAILED, post_json
from ._shared import (
    MAX_IMAGE_LINKS,
    UNAVAILABLE_FETCH,
    UNAVAILABLE_SEARCH,
    clamp_chars,
    image_links,
    wrap,
)

log = logging.getLogger("nora.search")

EXA_SEARCH_URL = "https://api.exa.ai/search"
EXA_CONTENTS_URL = "https://api.exa.ai/contents"

# Clamp requests to Exa's range of 1 to 10000 characters because larger requests fail. Enforce
# the caller's local cap separately.
_EXA_MAX_CHARACTERS = 10000
# Exa's bound on `livecrawlTimeout`, in milliseconds.
_EXA_MAX_LIVECRAWL_MS = 90000

# How to read a page that came from Exa's cache because the live read failed.
# It replaces the tool's own `ok` note (`_with_note` keeps a note already
# present), so it carries the stranger's-words rule too.
_SAVED_COPY_NOTE = (
    "I couldn't open the live page, so this is a saved copy from an earlier "
    "visit and may be out of date. Treat it as the page's words, not fact; say "
    "which page you read and that it is an older copy. Something missing from "
    "it is not proof it doesn't exist: say you couldn't confirm it, never that "
    "they're wrong."
)


class ExaSearchProvider:
    """Construct the Exa adapter only when selected, enabled and credentialed. Missing wiring
    leaves both tools unavailable.
    """

    def __init__(
        self,
        *,
        api_key: OutsideKey,
        url: str = EXA_SEARCH_URL,
        contents_url: str = EXA_CONTENTS_URL,
        search_type: str = "auto",
        max_results: int = 5,
        content_max_chars: int = 1500,
        extract_max_chars: int = 3000,
        fetch_max_age_hours: int = 24,
        timeout_seconds: float = 12.0,
    ) -> None:
        self._api_key = api_key
        self._url = url
        self._contents_url = contents_url
        self._search_type = search_type
        self._max_results = max_results
        self._content_max_chars = content_max_chars
        self._extract_max_chars = extract_max_chars
        self._fetch_max_age_hours = fetch_max_age_hours
        self._timeout_seconds = timeout_seconds

    async def search(self, *, query: str) -> dict[str, Any]:
        """Return ranked, bounded outside text. Only a successful empty search means nothing
        found.
        """
        try:
            return await self._search(query)
        except NoOutsideKeyError:
            return dict(UNAVAILABLE_SEARCH)
        except Exception:
            # Treat unexpected search errors as unavailable so they cannot abort the turn.
            log.exception("exa search failed")
            return dict(UNAVAILABLE_SEARCH)

    async def _search(self, query: str) -> dict[str, Any]:
        body = {
            "query": query,
            "numResults": self._max_results,
            "type": self._search_type,
            # Ask for no more text than the clamp will keep — the bytes we would
            # discard cost latency on the reply path for nothing.
            "contents": {"text": {"maxCharacters": self._request_chars(self._content_max_chars)}},
        }
        payload = await self._post(self._url, body, "exa search")
        if payload is None:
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
            # No relevance floor: Exa's results carry no score to measure
            # against one (module docstring). Its own ranking is the filter.
            title = str(item.get("title") or "")
            text = str(item.get("text") or "")
            body_text = f"{title}\n{text}".strip() if title else text
            if not body_text:
                continue
            clamped, truncated = clamp_chars(body_text, self._content_max_chars)
            truncated = truncated or self._exa_cut(text, self._content_max_chars)
            # Title + text are page-controlled → the whole body is wrapped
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
        """Fetch bounded raw page text. The tool stores it and wraps each returned slice at the
        disclosure boundary.
        """
        try:
            return await self._fetch(url, max_chars)
        except NoOutsideKeyError:
            return dict(UNAVAILABLE_FETCH)
        except Exception:
            # Treat unexpected extraction errors as unavailable so they cannot abort the turn.
            log.exception("exa contents failed")
            return dict(UNAVAILABLE_FETCH)

    async def _fetch(self, url: str, max_chars: int | None) -> dict[str, Any]:
        """Retry eligible failures against cache because a live crawl can miss saved text."""
        fresh, gone = await self._contents(url, self._fetch_max_age_hours, max_chars)
        # A gone page (404, 410) is not retried: its saved copy describes what no longer exists.
        if fresh.get("status") != "nothing_found" or gone or self._fetch_max_age_hours < 0:
            return fresh
        saved, _ = await self._contents(url, -1, max_chars)
        if saved.get("status") != "ok":
            return fresh
        # `note` right after `status`, before the page text it is about, the
        # order `_with_note` gives every other result.
        return {"status": "ok", "note": _SAVED_COPY_NOTE, "saved_copy": True,
                **{k: v for k, v in saved.items() if k != "status"}}

    async def _contents(
        self, url: str, max_age_hours: int, max_chars: int | None
    ) -> tuple[dict[str, Any], bool]:
        """Keep the page-gone signal internal to retry selection."""
        body: dict[str, Any] = {
            "urls": [url],
            "text": {"maxCharacters": self._request_chars(
                max_chars if max_chars is not None else self._extract_max_chars)},
            "extras": {"imageLinks": MAX_IMAGE_LINKS},   # links only, for `media_fetch`
            "maxAgeHours": max_age_hours,
        }
        if max_age_hours >= 0:
            # End the live crawl before the client deadline because a transport timeout prevents
            # cache fallback.
            body["livecrawlTimeout"] = self._livecrawl_timeout_ms()
        payload = await self._post(self._contents_url, body, "exa contents")
        return self._read_contents(url, payload, max_chars), self._says_gone(payload)

    def _livecrawl_timeout_ms(self) -> int:
        """Four seconds under the client timeout, within Exa's accepted range."""
        return max(1000, min(_EXA_MAX_LIVECRAWL_MS, int((self._timeout_seconds - 4) * 1000)))

    @staticmethod
    def _says_gone(payload: Any) -> bool:
        """Did the site answer 404 or 410 for this url?"""
        statuses = payload.get("statuses") if isinstance(payload, dict) else None
        if not isinstance(statuses, list):
            return False
        for entry in statuses:
            error = entry.get("error") if isinstance(entry, dict) else None
            if isinstance(error, dict) and error.get("httpStatusCode") in (404, 410):
                return True
        return False

    def _read_contents(self, url: str, payload: Any, max_chars: int | None) -> dict[str, Any]:
        if payload is None:
            return dict(UNAVAILABLE_FETCH)
        if not isinstance(payload, dict):
            log.warning("exa contents returned a non-object envelope")
            return dict(UNAVAILABLE_FETCH)
        results = payload.get("results")
        if not isinstance(results, list):
            # Missing or malformed results indicate an unknown response shape and cannot prove a
            # dead link.
            log.warning("exa contents envelope missing results")
            return dict(UNAVAILABLE_FETCH)
        if not results:
            # Require valid crawl statuses with empty results because otherwise a changed
            # envelope looks like a failed page.
            if not isinstance(payload.get("statuses"), list):
                log.warning("exa contents returned no results and no statuses")
                return dict(UNAVAILABLE_FETCH)
            return {"status": "nothing_found"}
        item = results[0]
        if not isinstance(item, dict):
            return {"status": "nothing_found"}
        text = str(item.get("text") or "")
        if not text:
            return {"status": "nothing_found"}
        cap = max_chars if max_chars is not None else self._extract_max_chars
        clamped, truncated = clamp_chars(text, cap)
        truncated = truncated or self._exa_cut(text, cap)
        # Return raw text for per-slice wrapping. Use text because Strands passes status plus
        # content through unchanged and a bare string then appears empty.
        out: dict[str, Any] = {
            "status": "ok",
            "url": url,
            "text": clamped,
            "truncated": truncated,
        }
        extras = item.get("extras")
        if images := image_links(extras.get("imageLinks") if isinstance(extras, dict) else None):
            out["images"] = images
        return out

    async def _post(self, url: str, body: dict[str, Any], what: str) -> Any | None:
        """Return None on request failure without exposing the API key in logs."""
        payload = await post_json(
            url, body,
            headers={"x-api-key": await key_now(self._api_key), "Content-Type": "application/json"},
            timeout_seconds=self._timeout_seconds, log=log, label=what,
        )
        return None if payload is POST_FAILED else payload

    @staticmethod
    def _request_chars(max_chars: int) -> int:
        """Nora's clamp, floored into Exa's accepted `maxCharacters` range."""
        return max(1, min(max_chars, _EXA_MAX_CHARACTERS))

    @classmethod
    def _exa_cut(cls, text: str, max_chars: int) -> bool:
        """Flag possible provider clipping because a partial page cannot establish completeness."""
        return len(text) >= cls._request_chars(max_chars)
