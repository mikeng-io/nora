"""HTTP client adapter talking exclusively to the isolated social write bridge.

Never talks to the read bridge (`bridge_server.py`) and never retries a mutative request on
timeout so at-most-once invocation holds strictly.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from collections.abc import Mapping
from typing import Any, cast, get_args

import aiohttp

from nora.domain.instagram_links import is_handle
from nora.domain.social_actions import (
    INSTAGRAM_ACT_GUARANTEES,
    INSTAGRAM_RATE_LIMITS,
    INSTAGRAM_WRITE_CAPS,
    REFUSAL_CODES,
    ActGuarantee,
    ActionFailureKind,
    ActionOutcome,
    ActionToken,
    ActProgress,
    HaltState,
    PendingFollowRequest,
    RateLimit,
    RequestsReadResult,
    WriteCap,
    closed_code,
)
from nora.infra.trace_propagation import propagation_headers

log = logging.getLogger("nora.infra.social.actions")

_BY_CODE: Mapping[str, ActionFailureKind] = {
    "account_halted": ActionFailureKind.HALT,
    "rate_limited": ActionFailureKind.RATE_LIMITED,
    "not_found": ActionFailureKind.NOT_FOUND,
    "unsupported": ActionFailureKind.UNSUPPORTED,
    "unavailable": ActionFailureKind.UNAVAILABLE,
    "nonce_store_unavailable": ActionFailureKind.UNAVAILABLE,
    "unreachable": ActionFailureKind.UNAVAILABLE,
    "auth_failed": ActionFailureKind.UNAVAILABLE,
    **dict.fromkeys(REFUSAL_CODES, ActionFailureKind.REFUSED),
}
#: An answer without the bridge's own code, from something in front of it or another server.
_BY_STATUS: Mapping[int, tuple[ActionFailureKind, str]] = {
    400: (ActionFailureKind.REFUSED, "refused"),
    401: (ActionFailureKind.REFUSED, "unauthorized"),
    403: (ActionFailureKind.REFUSED, "refused"),
    404: (ActionFailureKind.UNAVAILABLE, "unavailable"),
    429: (ActionFailureKind.RATE_LIMITED, "rate_limited"),
}


def _failed(status: int, body: Any) -> ActionOutcome:
    """Classify a failed act; without proof that it never ran, the outcome is uncertain."""
    code = _error_code(body)
    if code is None and status in _BY_STATUS:
        kind, code = _BY_STATUS[status]
        return ActionOutcome(ok=False, failure=kind, detail=code)
    code = closed_code(code, "uncertain")
    return ActionOutcome(
        ok=False, failure=_BY_CODE.get(code, ActionFailureKind.TIMEOUT), detail=code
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
        words: str = "",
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
        if words:
            payload["text"] = words
        status, body, transport_err = await self._post("/v1/actions", payload)
        if transport_err is not None:
            return ActionOutcome(
                ok=False, failure=_BY_CODE.get(transport_err, ActionFailureKind.TIMEOUT),
                detail=transport_err,
            )
        if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
            return ActionOutcome(ok=True)
        return _failed(status, body)

    async def act_progress(self, *, act_id: str) -> ActProgress:
        """Ask the bridge what became of an act whose answer was lost."""
        encoded = urllib.parse.quote(act_id, safe="")
        status, body, transport_err = await self._get(f"/v1/actions/{encoded}")
        if transport_err is not None or status != 200 or not isinstance(body, dict):
            return "unknown"
        progress = body.get("progress")
        return cast(ActProgress, progress) if progress in get_args(ActProgress) else "unknown"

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
            detail = closed_code(_error_code(body) or transport_err)
            return RequestsReadResult(status="unavailable", detail=detail)
        raw_items = body.get("items")
        names = [
            row.get("username") if isinstance(row, dict) else None for row in raw_items
        ] if isinstance(raw_items, list) else [None]
        # One malformed row makes the whole list untrustworthy, never a shorter or empty one.
        requests = tuple(
            PendingFollowRequest(username=name)
            for name in names if isinstance(name, str) and is_handle(name)
        )
        if len(requests) != len(names):
            return RequestsReadResult(status="unavailable", detail="bad_body")
        return RequestsReadResult(
            status="ok" if requests else "nothing_found", requests=requests
        )

    async def halt_state(self) -> HaltState:
        """Read the account's halt; a bridge that is missing or refuses is no halt."""
        encoded = urllib.parse.quote(self.account, safe="")
        status, body, transport_err = await self._get(f"/v1/halt/{encoded}")
        if transport_err is not None or status != 200 or not isinstance(body, dict):
            return "unavailable"
        halted = body.get("halted")
        if not isinstance(halted, bool):
            return "unavailable"
        return "halted" if halted else "clear"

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
        except aiohttp.ClientConnectorError:
            log.warning("social write bridge unreachable on POST %s", path)
            return 0, None, "unreachable"
        except Exception:  # noqa: BLE001 - never raises; the request may have been received
            log.warning("social write bridge dropped POST %s", path)
            return 0, None, "uncertain"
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
        except aiohttp.ClientConnectorError:
            log.warning("social write bridge unreachable on GET %s", path.split("?", 1)[0])
            return 0, None, "unreachable"
        except Exception:  # noqa: BLE001 - never raises; the request may have been received
            log.warning("social write bridge dropped GET %s", path.split("?", 1)[0])
            return 0, None, "uncertain"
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


__all__ = ["InstagramSocialActionAdapter"]
