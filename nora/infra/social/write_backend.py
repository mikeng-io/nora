"""Write backend that performs admitted acts through the Instagram session bridge.

That bridge holds the only logged-in session, and checks its one shared bearer before it looks
at the route. Today it serves no `/social` route, so a wrong bearer and a missing route would
answer differently for the same unbuilt act. `routes_enabled` therefore says whether the routes
exist: without it every call is `unsupported` and nothing is sent.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

from nora.domain.social_actions import ACTION_CODES, HALT_CODES, WriteCap
from nora.infra.social.write_bridge import UpstreamStateRead, UpstreamWriteResult, pushback
from nora.infra.trace_propagation import propagation_headers

log = logging.getLogger("nora.social.write_bridge")


def _code(body: object) -> str | None:
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    return code if isinstance(code, str) else None


def _failure(status: int, body: object) -> str:
    """Name a failed answer. Only a 4xx proves the act did not happen."""
    code = _code(body)
    if status == 429:
        return code if code in HALT_CODES else "http_429"
    if code in HALT_CODES:
        return code
    if status in (401, 403):
        return "auth_failed"
    if status in (404, 405, 501):
        return "not_found" if code == "not_found" else "unsupported"
    if 400 <= status < 500:
        return code if code in ACTION_CODES else "refused"
    return "timeout" if status == 504 or code == "timeout" else "uncertain"


class InstagramSessionWriteBackend:
    """`WriteBackend` over the instagram-bridge's `/social` write routes. Never raises or
    retries."""

    def __init__(
        self, *, base_url: str, auth_token: str, timeout_seconds: float = 20.0,
        routes_enabled: bool = False,
    ) -> None:
        if not base_url.strip() or not auth_token.strip():
            raise ValueError("instagram write backend requires base_url and auth_token")
        self._base_url = base_url.rstrip("/")
        self._auth_token = auth_token
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._routes_enabled = routes_enabled

    def _serves(self, network: str) -> bool:
        return self._routes_enabled and network == "instagram"

    async def perform(
        self, *, network: str, account: str, operation: str, canonical_target_id: str,
        idempotency_key: str | None = None,
    ) -> UpstreamWriteResult:
        if not self._serves(network):
            return UpstreamWriteResult(ok=False, code="unsupported", http_status=501)
        status, body = await self._call("POST", "/social/actions", payload={
            "account": account, "operation": operation,
            "canonical_target_id": canonical_target_id,
        })
        if isinstance(body, dict) and status == 200 and body.get("ok") is True:
            return UpstreamWriteResult(ok=True)
        code = body if isinstance(body, str) else _failure(status, body)
        return UpstreamWriteResult(ok=False, code=code, http_status=status)

    async def verify_state(
        self, *, network: str, account: str, verb: str, canonical_target_id: str,
    ) -> UpstreamStateRead:
        if not self._serves(network) or verb not in (WriteCap.FOLLOW, WriteCap.UNFOLLOW):
            return UpstreamStateRead("unavailable", "unsupported")
        status, body = await self._call("GET", "/social/state", query={
            "account": account, "canonical_target_id": canonical_target_id,
        })
        answer = body if status == 200 and isinstance(body, dict) else {}
        following, requested = answer.get("following"), answer.get("requested")
        if not isinstance(following, bool) or not isinstance(requested, bool):
            code = body if isinstance(body, str) else _failure(status, body)
            return UpstreamStateRead("pushback" if pushback(code) else "unavailable", code)
        # A private account answers a follow with a pending request, which is the follow's effect.
        connected = following or requested
        return UpstreamStateRead(
            "present" if connected == (verb == WriteCap.FOLLOW) else "absent")

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]:
        if not self._serves(network):
            return False, [], "unsupported"
        status, body = await self._call(
            "GET", "/social/requests", query={"account": account, "limit": str(limit)})
        if status != 200 or not isinstance(body, dict):
            return False, [], body if isinstance(body, str) else _failure(status, body)
        items = body.get("items")
        return (True, items, "ok") if isinstance(items, list) else (False, [], "bad_body")

    async def _call(
        self, method: str, path: str, *, payload: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> tuple[int, object]:
        """The status and JSON body, or status 0 and the code for a lost connection."""
        headers = {**propagation_headers(), "Authorization": f"Bearer {self._auth_token}"}
        status = 0
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.request(
                    method, f"{self._base_url}{path}", json=payload, params=query,
                    headers=headers, allow_redirects=False,
                ) as response,
            ):
                status = response.status
                text = await response.text()
        except aiohttp.ClientConnectorError:
            log.warning("instagram session bridge is unreachable on %s %s", method, path)
            return 0, "unavailable"
        except TimeoutError:
            log.warning("instagram session bridge timed out on %s %s", method, path)
            return (status, None) if status else (0, "timeout")
        except (aiohttp.ClientError, UnicodeDecodeError):
            log.warning("instagram session bridge dropped %s %s", method, path)
            return (status, None) if status else (0, "uncertain")
        try:
            body: object = json.loads(text)
        except ValueError:
            return status, None
        return status, body if isinstance(body, dict) else None


__all__ = ["InstagramSessionWriteBackend"]
