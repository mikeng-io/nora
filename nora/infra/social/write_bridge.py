"""Isolated authenticated write boundary for mutative social acts.

Enforces a frozen WRITE_ALLOWLIST, Bearer auth, signed non-replayable ActionToken checks,
per-account/per-verb rate limits and durable account-wide halt across restarts. Shared-session
limitation (Instagram): endpoint isolation narrows the protocol surface, not the shared session.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

from aiohttp import web

from nora.domain.instagram_links import SHORTCODE_RE, is_handle
from nora.domain.social_actions import (
    ActionToken,
    RateLimit,
    WriteCap,
    verify_action_token,
)

log = logging.getLogger("nora.social.write_bridge")

#: Frozen positive write allowlist. Never shared with `READ_ONLY_ALLOWLIST`.
WRITE_ALLOWLIST: MappingProxyType[tuple[str, str], str] = MappingProxyType(
    {
        ("instagram", WriteCap.LIKE.value): "media_like",
        ("instagram", WriteCap.UNLIKE.value): "media_unlike",
        ("instagram", WriteCap.SAVE.value): "media_save",
        ("instagram", WriteCap.UNSAVE.value): "media_unsave",
        ("instagram", WriteCap.FOLLOW.value): "user_follow",
        ("instagram", WriteCap.UNFOLLOW.value): "user_unfollow",
        ("instagram", WriteCap.APPROVE_REQUEST.value): "request_approve",
        ("instagram", WriteCap.REJECT_REQUEST.value): "request_reject",
    }
)

_ENGAGE_VERBS: frozenset[str] = frozenset(
    {WriteCap.LIKE.value, WriteCap.UNLIKE.value, WriteCap.SAVE.value, WriteCap.UNSAVE.value}
)
_RELATION_VERBS: frozenset[str] = frozenset(
    {
        WriteCap.FOLLOW.value,
        WriteCap.UNFOLLOW.value,
        WriteCap.APPROVE_REQUEST.value,
        WriteCap.REJECT_REQUEST.value,
    }
)
_IGID_RE = re.compile(r"[0-9]{1,19}")
_ACCOUNT_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_HALT_ERROR_CODES: frozenset[str] = frozenset(
    {"checkpoint", "challenge", "needs_human", "login_required", "rate_limited", "http_429"}
)
_ENGAGE_LIMIT = RateLimit(max_calls=15, window_seconds=3600.0, min_spacing_seconds=5.0)
_FOLLOW_LIMIT = RateLimit(max_calls=5, window_seconds=3600.0, min_spacing_seconds=15.0)
_REQUEST_LIMIT = RateLimit(max_calls=10, window_seconds=3600.0, min_spacing_seconds=5.0)
DEFAULT_INSTAGRAM_RATE_LIMITS: MappingProxyType[str, RateLimit] = MappingProxyType(
    {
        WriteCap.LIKE.value: _ENGAGE_LIMIT,
        WriteCap.UNLIKE.value: _ENGAGE_LIMIT,
        WriteCap.SAVE.value: _ENGAGE_LIMIT,
        WriteCap.UNSAVE.value: _ENGAGE_LIMIT,
        WriteCap.FOLLOW.value: _FOLLOW_LIMIT,
        WriteCap.UNFOLLOW.value: _FOLLOW_LIMIT,
        WriteCap.APPROVE_REQUEST.value: _REQUEST_LIMIT,
        WriteCap.REJECT_REQUEST.value: _REQUEST_LIMIT,
    }
)


@dataclass(frozen=True, slots=True)
class HaltRecord:
    """Persisted account-wide halt state written on checkpoint, challenge or 429."""

    account: str
    reason: str
    halted_at: str


@dataclass(frozen=True, slots=True)
class UpstreamWriteResult:
    """Result returned by the platform write backend behind the write bridge."""

    ok: bool
    code: str = "ok"
    http_status: int = 200


class WriteBackend(Protocol):
    """Platform-specific execution seam injected into `SocialWriteBridge`."""

    async def perform(
        self,
        *,
        network: str,
        account: str,
        operation: str,
        canonical_target_id: str,
        idempotency_key: str | None = None,
    ) -> UpstreamWriteResult: ...

    async def verify_state(
        self,
        *,
        network: str,
        account: str,
        verb: str,
        canonical_target_id: str,
    ) -> bool | None: ...

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]: ...


class DurableHaltStore:
    """Atomic JSON-backed account-wide halt state that survives bridge restarts."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._halted: dict[str, HaltRecord] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.exception("failed to load durable halt state from %s", self._path)
            return
        if not isinstance(raw, dict):
            return
        for account, entry in raw.items():
            if not isinstance(account, str) or not isinstance(entry, dict):
                continue
            reason = entry.get("reason")
            halted_at = entry.get("halted_at")
            if isinstance(reason, str) and isinstance(halted_at, str):
                self._halted[account] = HaltRecord(
                    account=account, reason=reason, halted_at=halted_at
                )

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            acct: {"reason": rec.reason, "halted_at": rec.halted_at}
            for acct, rec in sorted(self._halted.items())
        }
        tmp = self._path.with_name(f".{self._path.name}.{secrets.token_hex(6)}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._path)

    def get(self, account: str) -> HaltRecord | None:
        return self._halted.get(account)

    def is_halted(self, account: str) -> bool:
        return account in self._halted

    def halt(self, account: str, *, reason: str, at: datetime) -> HaltRecord:
        iso = at.astimezone(UTC).isoformat()
        record = HaltRecord(account=account, reason=reason, halted_at=iso)
        self._halted[account] = record
        self._persist()
        return record

    def clear(self, account: str) -> bool:
        if account not in self._halted:
            return False
        del self._halted[account]
        self._persist()
        return True


class ActionRateLimiter:
    """Hard per-account, per-verb sliding-window rate limiter with spacing and jitter."""

    def __init__(
        self,
        limits: Mapping[str, RateLimit],
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        self._limits = dict(limits)
        self._clock = clock
        self._sleep = sleep
        self._jitter_fn = jitter_fn or (
            lambda bound: (secrets.randbelow(10_000) / 10_000.0) * bound if bound > 0 else 0.0
        )
        self._history: dict[tuple[str, str], deque[float]] = {}

    async def acquire(self, account: str, verb: str) -> bool:
        """Reserve one call slot or return False when the per-account/per-verb ceiling is full."""
        limit = self._limits.get(verb)
        if limit is None:
            return False
        now = self._clock()
        key = (account, verb)
        bucket = self._history.setdefault(key, deque())
        cutoff = now - limit.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit.max_calls:
            return False
        wait_s = 0.0
        if bucket and limit.min_spacing_seconds > 0:
            elapsed = now - bucket[-1]
            if elapsed < limit.min_spacing_seconds:
                wait_s = limit.min_spacing_seconds - elapsed
        if limit.jitter_seconds > 0:
            wait_s += self._jitter_fn(limit.jitter_seconds)
        if wait_s > 0:
            await self._sleep(wait_s)
            now = self._clock()
        bucket.append(now)
        return True


def validate_canonical_target(network: str, verb: str, canonical_target_id: str) -> bool:
    """Bridge-side canonical target validation independent of the caller."""
    if not isinstance(canonical_target_id, str) or not canonical_target_id:
        return False
    if network != "instagram":
        return False
    prefix, sep, value = canonical_target_id.partition(":")
    if not sep or not value or "/" in value or "\\" in value or ".." in value:
        return False
    if verb in _ENGAGE_VERBS:
        return prefix == "post" and SHORTCODE_RE.fullmatch(value) is not None
    if verb in _RELATION_VERBS:
        return prefix == "account" and _IGID_RE.fullmatch(value) is not None
    return False


class SocialWriteBridge:
    """Authenticated HTTP server enforcing write isolation, token checks and durable halt."""

    def __init__(
        self,
        *,
        auth_token: str,
        signing_secret: bytes,
        halt_store: DurableHaltStore,
        backend: WriteBackend,
        recovery_token: str = "",
        rate_limits: Mapping[str, RateLimit] = DEFAULT_INSTAGRAM_RATE_LIMITS,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        if not auth_token or not signing_secret:
            raise ValueError("write bridge requires non-empty auth_token and signing_secret")
        self._auth_token = auth_token
        self._signing_secret = signing_secret
        self._recovery_token = recovery_token
        self._halt_store = halt_store
        self._backend = backend
        self._clock = clock
        self._seen_nonces: dict[str, int] = {}
        self._limiter = ActionRateLimiter(
            rate_limits, clock=clock, sleep=sleep, jitter_fn=jitter_fn
        )

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/health", self.health)
        app.router.add_post("/v1/actions", self.execute_action)
        app.router.add_get("/v1/requests", self.list_requests)
        app.router.add_get("/v1/state", self.verify_state)
        app.router.add_get("/v1/halt/{account}", self.halt_status)
        app.router.add_post("/v1/halt/{account}/recover", self.recover_halt)
        return app

    def _authorized_caller(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        scheme, sep, provided = header.partition(" ")
        if not sep or scheme.lower() != "bearer" or not provided:
            return False
        return hmac.compare_digest(provided, self._auth_token)

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def halt_status(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        account = request.match_info.get("account", "")
        if not _ACCOUNT_NAME_RE.fullmatch(account):
            return self._error(400, "invalid_account")
        record = self._halt_store.get(account)
        if record is None:
            return web.json_response({"halted": False, "account": account})
        return web.json_response(
            {
                "halted": True,
                "account": account,
                "reason": record.reason,
                "halted_at": record.halted_at,
            }
        )

    async def recover_halt(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        account = request.match_info.get("account", "")
        if not _ACCOUNT_NAME_RE.fullmatch(account):
            return self._error(400, "invalid_account")
        if not self._recovery_token:
            return self._error(403, "recovery_disabled")
        try:
            body: Any = await request.json()
        except ValueError:
            return self._error(400, "bad_json")
        provided = body.get("recovery_token") if isinstance(body, dict) else None
        if not isinstance(provided, str) or not hmac.compare_digest(provided, self._recovery_token):
            return self._error(403, "invalid_recovery_token")
        cleared = self._halt_store.clear(account)
        return web.json_response({"recovered": cleared, "account": account})

    async def list_requests(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        network = request.query.get("network", "")
        account = request.query.get("account", "")
        if network != "instagram" or not _ACCOUNT_NAME_RE.fullmatch(account):
            return self._error(400, "invalid_params")
        if self._halt_store.is_halted(account):
            return self._error(503, "account_halted")
        try:
            limit = max(1, min(int(request.query.get("limit", "20")), 50))
        except ValueError:
            limit = 20
        ok, raw_items, code = await self._backend.list_requests(
            network=network, account=account, limit=limit
        )
        if not ok:
            if code in _HALT_ERROR_CODES:
                self._activate_halt(account, code)
                return self._error(503, "account_halted")
            return self._error(502, code or "unavailable")
        sanitized = [
            {
                "username": row["username"],
                **(
                    {"full_name": row["full_name"].strip()[:64]}
                    if isinstance(row.get("full_name"), str) and row["full_name"].strip()
                    else {}
                ),
            }
            for row in raw_items
            if isinstance(row, dict)
            and isinstance(row.get("username"), str)
            and is_handle(row["username"])
        ][:limit]
        return web.json_response({"status": "ok", "items": sanitized})

    async def verify_state(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        network = request.query.get("network", "")
        account = request.query.get("account", "")
        verb = request.query.get("verb", "")
        target = request.query.get("canonical_target_id", "")
        if (
            not _ACCOUNT_NAME_RE.fullmatch(account)
            or (network, verb) not in WRITE_ALLOWLIST
            or not validate_canonical_target(network, verb, target)
        ):
            return self._error(400, "invalid_params")
        if self._halt_store.is_halted(account):
            return self._error(503, "account_halted")
        state = await self._backend.verify_state(
            network=network, account=account, verb=verb, canonical_target_id=target
        )
        return web.json_response({"status": "ok", "present": state})

    async def execute_action(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        try:
            body: Any = await request.json()
        except ValueError:
            return self._error(400, "bad_json")
        if not isinstance(body, dict):
            return self._error(400, "bad_body")
        parsed = self._parse_action_body(body)
        if isinstance(parsed, web.Response):
            return parsed
        account, network, verb, target, occasion, act_id, token, idem_key, operation = parsed
        ok, reason = verify_action_token(
            token,
            secret=self._signing_secret,
            now_s=int(self._clock()),
            expected_account=account,
            expected_network=network,
            expected_verb=verb,
            expected_target_id=target,
            expected_occasion=occasion,
            expected_act_id=act_id,
            seen_nonces=self._seen_nonces,
        )
        if not ok:
            log.warning("write bridge refused action token reason=%s", reason)
            return self._error(403, reason)
        if self._halt_store.is_halted(account):
            return self._error(503, "account_halted")
        if not await self._limiter.acquire(account, verb):
            return self._error(429, "rate_limited")
        result = await self._backend.perform(
            network=network,
            account=account,
            operation=operation,
            canonical_target_id=target,
            idempotency_key=idem_key,
        )
        if result.ok:
            return web.json_response({"status": "ok", "act_id": act_id})
        if result.http_status == 429 or result.code in _HALT_ERROR_CODES:
            self._activate_halt(account, result.code or f"http_{result.http_status}")
            return self._error(503, "account_halted")
        status = 404 if result.code == "not_found" else 502
        return self._error(status, result.code or "unavailable")

    def _parse_action_body(
        self, body: dict[str, Any]
    ) -> (
        tuple[str, str, str, str, str, str, ActionToken, str | None, str] | web.Response
    ):
        account = body.get("account")
        network = body.get("network")
        verb = body.get("verb")
        target = body.get("canonical_target_id")
        occasion = body.get("occasion")
        act_id = body.get("act_id")
        if not (
            isinstance(account, str) and account
            and isinstance(network, str) and network
            and isinstance(verb, str) and verb
            and isinstance(target, str) and target
            and isinstance(occasion, str) and occasion
            and isinstance(act_id, str) and act_id
        ):
            return self._error(400, "missing_fields")
        if not _ACCOUNT_NAME_RE.fullmatch(account):
            return self._error(400, "invalid_account")
        operation = WRITE_ALLOWLIST.get((network, verb))
        if operation is None:
            return self._error(403, "verb_not_allowed")
        if not validate_canonical_target(network, verb, target):
            return self._error(400, "invalid_target")
        token = ActionToken.from_dict(body.get("token"))
        if token is None:
            return self._error(403, "missing_token")
        raw_idem = body.get("idempotency_key")
        idem_key = raw_idem if isinstance(raw_idem, str) and raw_idem else None
        return account, network, verb, target, occasion, act_id, token, idem_key, operation

    def _activate_halt(self, account: str, reason: str) -> None:
        now_dt = datetime.fromtimestamp(self._clock(), tz=UTC)
        self._halt_store.halt(account, reason=reason, at=now_dt)
        log.error("social write bridge activated durable account-wide halt reason=%s", reason)

    @staticmethod
    def _error(status: int, code: str) -> web.Response:
        return web.json_response({"status": "error", "error": {"code": code}}, status=status)


__all__ = [
    "DEFAULT_INSTAGRAM_RATE_LIMITS",
    "WRITE_ALLOWLIST",
    "ActionRateLimiter",
    "DurableHaltStore",
    "HaltRecord",
    "SocialWriteBridge",
    "UpstreamWriteResult",
    "WriteBackend",
    "validate_canonical_target",
]
