"""Return transport status and HTTP response separately because the collector must distinguish
account refusal from network failure.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("nora.presence.life360")

# Keep this provider on urllib because aiohttp receives an HTML challenge. Run blocking calls in
# the executor to preserve collector responsiveness.

# A bounded slice of any body is kept for logging and for the canary's
# non-JSON detection; a challenge page can be large and none of it is trusted.
_MAX_BODY = 2000


@dataclass(frozen=True)
class HttpResult:
    """The outcome of one request. `json` is the decoded body when it parsed,
    else None; `text` is the raw body (bounded) regardless, so the canary can
    see a challenge page and a log line can name what arrived."""

    ok: bool          # a response was received (transport succeeded)
    status: int       # HTTP status, or 0 when transport failed
    json: Any | None  # decoded JSON, or None when the body was not JSON
    text: str         # raw body, bounded — never trusted, only inspected

    @property
    def is_json(self) -> bool:
        return self.json is not None


async def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    data: dict[str, str] | None = None,
    timeout_seconds: float,
) -> HttpResult:
    """Run the blocking request off the event loop and return a typed result even on transport
    failure.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, _blocking_request, method, url, headers, data, timeout_seconds
    )


def _blocking_request(
    method: str,
    url: str,
    headers: dict[str, str],
    data: dict[str, str] | None,
    timeout_seconds: float,
) -> HttpResult:
    """HTTP errors still count as answers. False with status zero means no response."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        # Guards against a file:/custom scheme reaching urlopen (S310). The URLs
        # are module constants today, but this keeps that a fact, not a hope.
        log.warning("life360 refusing non-http(s) url: %s", url)
        return HttpResult(ok=False, status=0, json=None, text="")
    body_bytes = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body_bytes, method=method)  # noqa: S310 — scheme checked above
    for name, value in headers.items():
        req.add_header(name, value)
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as response:  # noqa: S310 — scheme checked above
                status = response.status
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as http_error:
            # A response WAS received, it was just a 4xx/5xx (Cloudflare's HTML
            # 403 lands here) — keep the status and body so the canary can see it.
            status = http_error.code
            raw = http_error.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        # Broad and never re-raised: this runs inside the collector loop, and a
        # transport failure must degrade to a value the loop classifies, not take
        # the daemon down. urllib raises URLError, socket.timeout, ssl.SSLError.
        log.warning("life360 %s %s unreachable: %s", method, url, exc)
        return HttpResult(ok=False, status=0, json=None, text="")
    body: Any | None
    try:
        # Parse before clipping the log copy because truncated JSON would resemble a challenge
        # page.
        body = json.loads(raw)
    except ValueError:
        body = None
    return HttpResult(ok=True, status=status, json=body, text=raw[:_MAX_BODY])
