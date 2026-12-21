"""HTTP JSON POST mechanics shared by search provider adapters."""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

POST_FAILED = object()


async def post_json(
    url: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_seconds: float,
    log: logging.Logger,
    label: str,
    accept: tuple[int, ...] = (200,),
) -> Any:
    """Return the JSON payload of an accepted status; other statuses and decode failures
    remain unavailable."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with (
        aiohttp.ClientSession(timeout=timeout) as session,
        session.post(url, json=body, headers=headers) as response,
    ):
        text = await response.text()
        if response.status not in accept:
            log.warning("%s answered %s", label, response.status)
            return POST_FAILED
    try:
        return json.loads(text)
    except ValueError:
        log.warning("%s did not return JSON", label)
        return POST_FAILED
