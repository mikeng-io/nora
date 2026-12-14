"""Send Google Maps requests with explicit field masks because a wildcard bills for unrendered
data such as geometry and step instructions. A request without a mask is refused. The key
travels in a header, never in the body or the URL.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

log = logging.getLogger("nora.routes")


async def post_json(
    url: str,
    *,
    api_key: str,
    field_mask: str,
    body: dict[str, Any],
    timeout_seconds: float,
) -> Any | None:
    """Return decoded JSON or None on transport, status or decoding failure so downstream
    results cannot imply a completed search.
    """
    if not field_mask:
        # A programming error, not a runtime one: a Google call with no field
        # mask is billed for everything. Refused here rather than sent.
        log.error("routes call to %s attempted with no field mask", url)
        return None
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
    }
    try:
        timeout_config = aiohttp.ClientTimeout(total=timeout_seconds)
        async with (
            aiohttp.ClientSession(timeout=timeout_config) as session,
            session.post(url, json=body, headers=headers) as response,
        ):
            text = await response.text()
            if response.status != 200:
                # Google's error body names the reason; log a bounded slice of
                # it (never the key — it is a header, not in this text) so a 400
                # from a bad request is diagnosable without a second probe.
                log.warning("routes %s answered %s: %s", url, response.status, text[:200])
                return None
            try:
                return json.loads(text)
            except ValueError:
                log.warning("routes %s did not return JSON", url)
                return None
    except Exception as exc:                                        # noqa: BLE001
        # Contain unexpected client errors because an optional route lookup must not silence the
        # turn.
        log.warning("routes %s unreachable: %s", url, exc)
        return None
