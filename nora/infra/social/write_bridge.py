"""Isolated authenticated write boundary for mutative social acts.

Enforces a frozen WRITE_ALLOWLIST, Bearer auth, signed single-use ActionToken checks,
durable per-account, per-verb ceilings and a durable account-wide halt. Shared-session limitation
(Instagram): this isolates the protocol surface, not the session, which the read and message
routes also use; a checkpoint earned here stops them too.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Literal, NamedTuple, Protocol, TypeVar

from aiohttp import web

from nora.domain.instagram_links import SHORTCODE_RE, is_handle
from nora.domain.social_actions import (
    HALT_CODES,
    INSTAGRAM_RATE_LIMITS,
    STORY_CAPS,
    STORY_ID_RE,
    TIER3_CAPS,
    ActionToken,
    ActProgress,
    RateLimit,
    WriteCap,
    closed_code,
    verify_action_token,
)
from nora.domain.summons import PUBLIC_REPLY_MAX_CHARS
from nora.infra.social.write_state import (
    ActionRateLimiter,
    DurableHaltStore,
    HaltRecord,
    HaltStoreError,
    NonceLedger,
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
        ("instagram", WriteCap.COMMENT.value): "media_comment",
    }
)

_ENGAGE_VERBS: frozenset[str] = frozenset(
    {WriteCap.LIKE.value, WriteCap.UNLIKE.value, WriteCap.SAVE.value, WriteCap.UNSAVE.value}
)
_PUBLISH_VERBS: frozenset[str] = frozenset(verb.value for verb in TIER3_CAPS)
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
DEFAULT_INSTAGRAM_RATE_LIMITS: MappingProxyType[str, RateLimit] = MappingProxyType(
    {cap.value: limit for cap, limit in INSTAGRAM_RATE_LIMITS.items()}
)
#: How a backend result reads to the caller; any other failure is 502.
_RESULT_STATUS = MappingProxyType({"not_found": 404, "unsupported": 501, "unavailable": 503})
#: Acts whose progress is remembered. A forgotten one reads `unknown`, which settles nothing.
_MAX_ACTS = 10_000

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class UpstreamWriteResult:
    """Result returned by the platform write backend behind the write bridge."""

    ok: bool
    code: str = "ok"
    http_status: int = 200


@dataclass(frozen=True, slots=True)
class UpstreamStateRead:
    """Whether the state a verb asks for holds now, or why that could not be read."""

    state: Literal["present", "absent", "unavailable", "pushback"]
    code: str = "ok"


def pushback(code: str, http_status: int = 0) -> str | None:
    """The halt reason when the platform is pushing back, else None."""
    if code in HALT_CODES:
        return code
    return "http_429" if http_status == 429 or code == "rate_limited" else None


class WriteBackend(Protocol):
    """Platform execution seam behind `SocialWriteBridge`, checks already made."""

    async def perform(
        self, *, network: str, account: str, operation: str, canonical_target_id: str,
        idempotency_key: str | None = None, text: str = "",
    ) -> UpstreamWriteResult: ...

    async def verify_state(
        self, *, network: str, account: str, verb: str, canonical_target_id: str,
    ) -> UpstreamStateRead: ...

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]: ...


class _Action(NamedTuple):
    account: str
    network: str
    verb: str
    target: str
    occasion: str
    act_id: str
    token: ActionToken
    idempotency_key: str | None
    operation: str
    text: str


def validate_canonical_target(network: str, verb: str, canonical_target_id: str) -> bool:
    """Bridge-side canonical target validation independent of the caller."""
    if not isinstance(canonical_target_id, str) or not canonical_target_id:
        return False
    if network != "instagram":
        return False
    prefix, sep, value = canonical_target_id.partition(":")
    if not sep or not value or "/" in value or "\\" in value or ".." in value:
        return False
    if prefix == "story":
        return verb in STORY_CAPS and STORY_ID_RE.fullmatch(value) is not None
    if verb in _ENGAGE_VERBS | _PUBLISH_VERBS:
        return prefix == "post" and SHORTCODE_RE.fullmatch(value) is not None
    if verb in _RELATION_VERBS:
        return prefix == "account" and _IGID_RE.fullmatch(value) is not None
    return False


def _valid_text(verb: str, text: object) -> bool:
    """A publication carries its words, one short comment; no other verb carries any."""
    if verb not in _PUBLISH_VERBS:
        return text == ""
    return isinstance(text, str) and bool(text.strip()) and len(text) <= PUBLIC_REPLY_MAX_CHARS


def _handles(rows: object) -> list[str] | None:
    """Every row's handle, or None when any row is malformed."""
    if not isinstance(rows, list):
        return None
    names = [row.get("username") if isinstance(row, dict) else None for row in rows]
    handles = [name for name in names if isinstance(name, str) and is_handle(name)]
    return handles if len(handles) == len(rows) else None


def _same(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8", "replace"), expected.encode("utf-8"))


class SocialWriteBridge:
    """Authenticated HTTP server enforcing write isolation, token checks and durable halt."""

    def __init__(
        self,
        *,
        auth_token: str,
        signing_secret: bytes,
        halt_store: DurableHaltStore,
        nonces: NonceLedger,
        backend: WriteBackend,
        recovery_token: str = "",
        rate_limits: Mapping[str, RateLimit] = DEFAULT_INSTAGRAM_RATE_LIMITS,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        limiter: ActionRateLimiter | None = None,
    ) -> None:
        if not auth_token or not signing_secret:
            raise ValueError("write bridge requires non-empty auth_token and signing_secret")
        self._auth_token = auth_token
        self._signing_secret = signing_secret
        self._recovery_token = recovery_token
        self._halt_store = halt_store
        self._backend = backend
        self._clock = clock
        self._nonces = nonces
        self._limiter = limiter or ActionRateLimiter(
            rate_limits, path=nonces.path, clock=clock, sleep=sleep)
        # ponytail: process memory; a restart forgets every act, and a forgotten act stays
        # uncertain rather than failed. Keep it in the nonce ledger if that ever matters.
        self._progress: dict[str, ActProgress] = {}

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/health", self.health)
        app.router.add_post("/v1/actions", self.execute_action)
        app.router.add_get("/v1/actions/{act_id}", self.act_progress)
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
        return _same(provided, self._auth_token)

    async def health(self, request: web.Request) -> web.Response:
        if self._halt_store.latched:
            return self._error(503, "halt_store_unreadable")
        return web.json_response({"ok": True})

    async def act_progress(self, request: web.Request) -> web.Response:
        if not self._authorized_caller(request):
            return self._error(401, "unauthorized")
        progress = self._progress.get(request.match_info["act_id"], "unknown")
        return web.json_response({"status": "ok", "progress": progress})

    async def _ask(
        self, account: str, call: Callable[[], Awaitable[_T]], *, lost: _T,
        halts: Callable[[_T], str | None],
    ) -> _T | None:
        """Ask the platform, halting the account on pushback. None means nothing was asked."""
        try:
            with self._halt_store.outstanding():
                try:
                    answer = await call()
                except Exception:
                    log.exception("write backend raised; its answer is unknown")
                    answer = lost
                if (reason := halts(answer)) is not None:
                    self._activate_halt(account, reason)
                return answer
        except OSError:
            log.exception("halt marker could not be written; the platform was not asked")
            return None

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
        if not isinstance(provided, str) or not _same(provided, self._recovery_token):
            return self._error(403, "invalid_recovery_token")
        try:
            cleared = self._halt_store.recover(account)
        except OSError:
            log.exception("halt recovery could not be written; the account stays halted")
            return self._error(503, "account_halted")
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
        lost: tuple[bool, list[dict[str, Any]], str] = (False, [], "unavailable")
        ok, rows, code = await self._ask(
            account,
            lambda: self._backend.list_requests(network=network, account=account, limit=limit),
            lost=lost, halts=lambda answer: None if answer[0] else pushback(answer[2]),
        ) or lost
        if not ok:
            if self._halt_store.is_halted(account):
                return self._error(503, "account_halted")
            return self._error(502, closed_code(code))
        handles = _handles(rows)
        if handles is None:
            log.warning("write backend returned a malformed follow request list")
            return self._error(502, "bad_body")
        return web.json_response(
            {"status": "ok", "items": [{"username": name} for name in handles[:limit]]}
        )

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
        lost = UpstreamStateRead("unavailable", "unavailable")
        read = await self._ask(
            account,
            lambda: self._backend.verify_state(
                network=network, account=account, verb=verb, canonical_target_id=target),
            lost=lost,
            halts=lambda answer: (pushback(answer.code) or "http_429")
            if answer.state == "pushback" else None,
        ) or lost
        if read.state == "pushback":
            return self._error(503, "account_halted")
        if read.state == "unavailable":
            code = closed_code(read.code)
            return self._error(_RESULT_STATUS.get(code, 502), code)
        return web.json_response({"status": "ok", "present": read.state == "present"})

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
        if refusal := self._admit(parsed):
            return refusal
        claim = self._nonces.claim(
            parsed.token.nonce, expires_at=parsed.token.expires_at, now_s=int(self._clock())
        )
        if claim == "replayed":
            return self._error(403, "replayed_nonce")
        if claim != "claimed":
            return self._error(503, "nonce_store_unavailable")
        # From here the act may run however long the caller waits, so its progress is kept.
        self._note(parsed.act_id, "in_flight")
        progress: ActProgress = "uncertain"
        try:
            response, progress = await self._dispatch(parsed)
            return response
        finally:
            self._note(parsed.act_id, progress)

    def _note(self, act_id: str, progress: ActProgress) -> None:
        self._progress[act_id] = progress
        while len(self._progress) > _MAX_ACTS:
            del self._progress[next(iter(self._progress))]

    async def _dispatch(self, action: _Action) -> tuple[web.Response, ActProgress]:
        if not await self._limiter.acquire(action.account, action.verb):
            return self._error(429, "rate_limited"), "not_done"
        # The wait can outlast the token, or another verb can halt the account meanwhile.
        if refusal := self._admit(action):
            return refusal, "not_done"
        return await self._perform(action)

    def _admit(self, action: _Action) -> web.Response | None:
        """Check the token and the halt as they stand now."""
        ok, reason = verify_action_token(
            action.token,
            secret=self._signing_secret,
            now_s=int(self._clock()),
            expected_account=action.account,
            expected_network=action.network,
            expected_verb=action.verb,
            expected_target_id=action.target,
            expected_occasion=action.occasion,
            expected_act_id=action.act_id,
            expected_text=action.text,
        )
        if not ok:
            log.warning("write bridge refused action token reason=%s", reason)
            return self._error(403, reason)
        if self._halt_store.is_halted(action.account):
            return self._error(503, "account_halted")
        return None

    async def _perform(self, action: _Action) -> tuple[web.Response, ActProgress]:
        def halts(answer: UpstreamWriteResult) -> str | None:
            return None if answer.ok else pushback(answer.code, answer.http_status)

        result = await self._ask(
            action.account,
            lambda: self._backend.perform(
                network=action.network,
                account=action.account,
                operation=action.operation,
                canonical_target_id=action.target,
                idempotency_key=action.idempotency_key,
                text=action.text,
            ),
            # It may have reached the platform first, so nothing here may say it failed.
            lost=UpstreamWriteResult(ok=False, code="uncertain", http_status=502), halts=halts,
        )
        if result is None:
            return self._error(503, "unavailable"), "not_done"
        if result.ok:
            return web.json_response({"status": "ok", "act_id": action.act_id}), "done"
        if halts(result) is not None:
            return self._error(503, "account_halted"), "not_done"
        code = closed_code(result.code, "uncertain")
        return (
            self._error(_RESULT_STATUS.get(code, 502), code),
            "uncertain" if code in ("timeout", "uncertain") else "not_done",
        )

    def _parse_action_body(
        self, body: dict[str, Any]
    ) -> _Action | web.Response:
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
        text = body.get("text", "")
        if not _valid_text(verb, text):
            return self._error(400, "invalid_text")
        token = ActionToken.from_dict(body.get("token"))
        if token is None:
            return self._error(403, "missing_token")
        raw_idem = body.get("idempotency_key")
        idem_key = raw_idem if isinstance(raw_idem, str) and raw_idem else None
        return _Action(
            account, network, verb, target, occasion, act_id, token, idem_key, operation, text
        )

    def _activate_halt(self, account: str, reason: str) -> None:
        try:
            self._halt_store.halt(
                account, reason=reason, at=datetime.fromtimestamp(self._clock(), tz=UTC)
            )
        except HaltStoreError:
            log.exception("a halt could not be stored; every account is denied until recovery")
        log.error(
            "social write bridge activated durable account-wide halt reason=%s. It stops social "
            "acts only: reads and messages use the same login, so a checkpoint has stopped them "
            "too until a person logs in again", reason)

    @staticmethod
    def _error(status: int, code: str) -> web.Response:
        return web.json_response({"status": "error", "error": {"code": code}}, status=status)


__all__ = [
    "DEFAULT_INSTAGRAM_RATE_LIMITS",
    "WRITE_ALLOWLIST",
    "ActionRateLimiter",
    "DurableHaltStore",
    "HaltRecord",
    "NonceLedger",
    "SocialWriteBridge",
    "UpstreamStateRead",
    "UpstreamWriteResult",
    "WriteBackend",
    "pushback",
    "validate_canonical_target",
]
