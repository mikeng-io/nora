"""Ask the collector to refresh so Nora needs no Life360 credentials. False tells location_read
to fall back to the last stored fix.
"""

from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger("nora.presence_refresh")


class HttpLocationRefresher:
    """Allow longer than the collector's deadline because the phone ping can take the full
    interval. True means a fresh fix was written. Failures return False.
    """

    def __init__(self, *, base_url: str, timeout_seconds: float = 10.0, key: str = "") -> None:
        self._headers = {"Authorization": "Bearer " + key} if key else {}
        self._url = base_url.rstrip("/") + "/refresh"
        self._timeout_seconds = timeout_seconds

    async def refresh(self, *, person_id: str) -> bool:
        try:
            timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.post(self._url, params={"person_id": person_id},
                             headers=self._headers) as response,
            ):
                await response.read()
                return response.status == 200
        except Exception as exc:  # noqa: BLE001 — never load-bearing
            log.warning("live location refresh unreachable: %s", exc)
            return False
