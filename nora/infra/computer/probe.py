"""Probe a nonexistent scope because open health checks cannot reveal an invalid token and
listing a missing scope creates nothing. Record errors as answered=False so an exception cannot
silently end monitoring.
"""

from __future__ import annotations

import logging

import aiohttp

from nora.domain.computer import ComputerCallObserver

log = logging.getLogger("nora.computer")

__all__ = ["PROBE_SCOPE", "ComputerdProbe"]

#: A valid scope key (16 lowercase hex) that no room maps to: a room's scope is
#: the first 32 hex of a sha256, so a run of zeros is a scope nothing creates.
PROBE_SCOPE = "0" * 16


class ComputerdProbe:
    def __init__(
        self, *, base_url: str, token: str, observer: ComputerCallObserver,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._url = base_url.rstrip("/") + "/v1/files"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._observer = observer
        self._timeout = timeout_seconds

    async def probe_once(self) -> bool:
        """One authenticated, read-only call; reports the outcome to the
        observer and returns it."""
        answered = await self._answered()
        try:
            self._observer.probe(answered)
        except Exception:
            log.exception("computer probe observer failed")
        return answered

    async def _answered(self) -> bool:
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self._timeout),
                ) as session,
                session.post(
                    self._url, headers=self._headers,
                    json={"scope": PROBE_SCOPE, "pattern": "*"},
                ) as response,
            ):
                if response.status != 200:
                    log.info("computerd probe: HTTP %s", response.status)
                    return False
                body = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            log.info("computerd probe failed: %s: %s", type(exc).__name__, exc)
            return False
        except Exception:
            log.exception("computerd probe failed unexpectedly")
            return False
        # A 200 whose body is not computerd's answer is not computerd (a
        # captive page, a proxy): an answer has a status in the port's words.
        return isinstance(body, dict) and body.get("status") in ("ok", "nothing_found")
