"""HTTP client adapter talking exclusively to the isolated social write bridge.

Never talks to the read bridge (`bridge_server.py`) and never retries a mutative request on
timeout so at-most-once invocation holds strictly.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

import aiohttp

from nora.domain.instagram_links import is_handle
from nora.domain.social_actions import (
    ActGuarantee,
    ActionFailureKind,
    ActionOutcome,
    ActionToken,
    PendingFollowRequest,
    RateLimit,
    RequestsReadResult,
    WriteCap,
)
from nora.infra.social.write_bridge import DEFAULT_INSTAGRAM_RATE_LIMITS
from nora.infra.trace_propagation import propagation_headers

log = logging.getLogger("nora.infra.social.actions")

#: Instagram API accepts no idempotency keys; follow/unfollow can be reconciled by read-back.
INSTAGRAM_ACT_GUARANTEES: MappingProxyType[WriteCap, ActGuarantee] = MappingProxyType(
    {
        WriteCap.LIKE: "unknown",
        WriteCap.UNLIKE: "unknown",
        WriteCap.SAVE: "unknown",
        WriteCap.UNSAVE: "unknown",
        WriteCap.FOLLOW: "read_back",
        WriteCap.UNFOLLOW: "read_back",
        WriteCap.APPROVE_REQUEST: "unknown",
        WriteCap.REJECT_REQUEST: "unknown",
    }
)

INSTAGRAM_WRITE_CAPS: frozenset[WriteCap] = frozenset(WriteCap)

INSTAGRAM_RATE_LIMITS: MappingProxyType[WriteCap, RateLimit] = MappingProxyType(
    {cap: DEFAULT_INSTAGRAM_RATE_LIMITS[cap.value] for cap in INSTAGRAM_ACT_GUARANTEES}
)


class InstagramSocialActionAdapter:
    """Capability-declared Instagram adapter backed by the authenticated write bridge."""

    network: str = "instagram"
    write_caps: frozenset[WriteCap] = INSTAGRAM_WRITE_CAPS
    guarantees: Mapping[WriteCap, ActGuarantee] = INSTAGRAM_ACT_GUARANTEES
    rate_limits: Mapping[WriteCap, RateLimit] = INSTAGRAM_RATE_LIMITS

    def __init__(
        self,
        *,
        base_url: str,
        auth_token: str,
        account: str = "primary",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not base_url.strip() or not auth_token.strip() or not account.strip():
            raise ValueError("instagram action adapter requires base_url, auth_token and account")
        self._base_url = base_url.rstrip("/")
        self._auth_token = auth_token
        self.account = account.strip()
        self._timeout_seconds = timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {
            **propagation_headers(),
            "Authorization": f"Bearer {self._auth_token}",
        }

    async def execute(
        self,
        *,
        verb: WriteCap,
        canonical_target_id: str,
        token: ActionToken,
        idempotency_key: str | None = None,
    ) -> ActionOutcome:
        """Send one signed action request to the isolated write bridge without retrying."""
        if verb not in self.write_caps or verb is WriteCap.LIST_REQUESTS:
            return ActionOutcome(
                ok=False, failure=ActionFailureKind.UNSUPPORTED, detail="unsupported"
            )
        payload: dict[str, Any] = {
            "account": self.account,
            "network": self.network,
            "verb": verb.value,
            "canonical_target_id": canonical_target_id,
            "occasion": token.occasion,
            "act_id": token.act_id,
            "token": token.to_dict(),
        }
        if idempotency_key:
            payload["idempotency_key"] = idempotency_key
        status, body, transport_err = await self._post("/v1/actions", payload)
        if transport_err == "timeout":
            return ActionOutcome(ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")
        if transport_err is not None:
            return ActionOutcome(
                ok=False, failure=ActionFailureKind.UNAVAILABLE, detail=transport_err
            )
        if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
            return ActionOutcome(ok=True)
        code = _error_code(body) or f"http_{status}"
        if code == "account_halted":
            return ActionOutcome(ok=False, failure=ActionFailureKind.HALT, detail=code)
        if status == 429 or code == "rate_limited":
            return ActionOutcome(ok=False, failure=ActionFailureKind.RATE_LIMITED, detail=code)
        if status == 404 or code == "not_found":
            return ActionOutcome(ok=False, failure=ActionFailureKind.NOT_FOUND, detail=code)
        if status in (400, 401, 403):
            return ActionOutcome(ok=False, failure=ActionFailureKind.REFUSED, detail=code)
        return ActionOutcome(ok=False, failure=ActionFailureKind.UNAVAILABLE, detail=code)

    async def verify_state(
        self,
        *,
        verb: WriteCap,
        canonical_target_id: str,
    ) -> bool | None:
        """Read back destination state for verbs declaring `read_back` reconciliation."""
        if self.guarantees.get(verb) != "read_back":
            return None
        query = urllib.parse.urlencode(
            {
                "network": self.network,
                "account": self.account,
                "verb": verb.value,
                "canonical_target_id": canonical_target_id,
            }
        )
        status, body, transport_err = await self._get(f"/v1/state?{query}")
        if transport_err is not None or status != 200 or not isinstance(body, dict):
            return None
        present = body.get("present")
        return present if isinstance(present, bool) else None

    async def list_requests(self, *, limit: int = 20) -> RequestsReadResult:
        """Read pending follow requests for the account; never creates an act."""
        query = urllib.parse.urlencode(
            {
                "network": self.network,
                "account": self.account,
                "limit": max(1, min(limit, 50)),
            }
        )
        status, body, transport_err = await self._get(f"/v1/requests?{query}")
        if transport_err is not None or status != 200 or not isinstance(body, dict):
            code = _error_code(body) if isinstance(body, dict) else None
            detail = code or transport_err or f"http_{status}"
            return RequestsReadResult(status="unavailable", detail=detail)
        raw_items = body.get("items")
        if not isinstance(raw_items, list):
            return RequestsReadResult(status="unavailable", detail="bad_body")
        requests = tuple(
            PendingFollowRequest(
                username=row["username"],
                full_name=row["full_name"].strip()[:64]
                if isinstance(row.get("full_name"), str) and row["full_name"].strip()
                else None,
            )
            for row in raw_items
            if isinstance(row, dict)
            and isinstance(row.get("username"), str)
            and is_handle(row["username"])
        )
        if not requests:
            return RequestsReadResult(status="nothing_found", requests=())
        return RequestsReadResult(status="ok", requests=requests)

    async def is_halted(self) -> bool:
        """Fail-closed: return True when halted or when halt status cannot be read."""
        encoded = urllib.parse.quote(self.account, safe="")
        status, body, transport_err = await self._get(f"/v1/halt/{encoded}")
        if transport_err is not None or status != 200 or not isinstance(body, dict):
            return True
        halted = body.get("halted")
        return halted is not False

    async def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, Any, str | None]:
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.post(
                    f"{self._base_url}{path}", json=payload, headers=self._headers()
                ) as response,
            ):
                status = response.status
                text = await response.text()
        except TimeoutError:
            log.warning("social write bridge timed out on POST %s", path)
            return 0, None, "timeout"
        except Exception:  # noqa: BLE001 - never raises; maps transport failure to unavailable
            log.warning("social write bridge unreachable on POST %s", path)
            return 0, None, "unreachable"
        try:
            return status, json.loads(text), None
        except ValueError:
            return status, None, None

    async def _get(self, path: str) -> tuple[int, Any, str | None]:
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.get(f"{self._base_url}{path}", headers=self._headers()) as response,
            ):
                status = response.status
                text = await response.text()
        except TimeoutError:
            log.warning("social write bridge timed out on GET %s", path.split("?", 1)[0])
            return 0, None, "timeout"
        except Exception:  # noqa: BLE001 - never raises; maps transport failure to unavailable
            log.warning("social write bridge unreachable on GET %s", path.split("?", 1)[0])
            return 0, None, "unreachable"
        try:
            return status, json.loads(text), None
        except ValueError:
            return status, None, None


def _error_code(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    err = body.get("error")
    code = err.get("code") if isinstance(err, dict) else None
    return code if isinstance(code, str) and code else None


__all__ = [
    "INSTAGRAM_ACT_GUARANTEES",
    "INSTAGRAM_RATE_LIMITS",
    "INSTAGRAM_WRITE_CAPS",
    "InstagramSocialActionAdapter",
]
