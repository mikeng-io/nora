"""Sign in with a one-time code Nora sends to a person's own chat account."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid

from nora.domain.authentication import (
    AccountAuthentication,
    AuthenticationMethod,
    AuthenticationResult,
    OpenedSession,
)
from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.otp import OtpUnavailableError
from nora.domain.otp_account import CODE_ISSUER
from nora.people.app.authentication import AccountSessions
from nora.people.domain.sessions import SessionOpener, SignInCodes

log = logging.getLogger("nora.people.sign_in")

SESSION_ISSUER = "kratos"

_PLATFORM_METHODS: dict[str, AuthenticationMethod] = {
    "signal": "signal_code",
    "whatsapp": "whatsapp_code",
}


class CodeSignIn:
    """Coordinate sign-in code requests (background, bounded) and code redemption
    (verify code -> open Kratos session -> record account binding, or end the session)."""

    def __init__(
        self,
        *,
        codes: SignInCodes,
        opener: SessionOpener,
        account_sessions: AccountSessions,
        max_in_flight: int = 32,
    ) -> None:
        if not codes.managed:
            raise ValueError("sign-in with a code requires managed identity")
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be at least 1")
        self._codes = codes
        self._opener = opener
        self._account_sessions = account_sessions
        self._max_in_flight = max_in_flight
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    def request_code(self, *, platform: str, account: str) -> str:
        """Mint a challenge id immediately and schedule delivery on a bounded background task."""
        if platform not in _PLATFORM_METHODS:
            raise ValueError(f"unsupported sign-in platform: {platform!r}")
        if not account or not account.strip():
            raise ValueError("sign-in account must not be blank")
        challenge_id = uuid.uuid4()
        if self._closed or len(self._tasks) >= self._max_in_flight:
            log.warning("sign-in code delivery skipped: capacity or shutdown")
            return str(challenge_id)
        task: asyncio.Task[None] = asyncio.create_task(
            self._deliver(challenge_id=challenge_id, identifier=account, platform=platform),
            context=contextvars.Context(),
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return str(challenge_id)

    async def _deliver(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str,
    ) -> None:
        try:
            await self._codes.deliver_request(
                challenge_id=challenge_id,
                identifier=identifier,
                platform=platform,
                purpose="sign_in",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — never leak account, challenge or code
            log.error("sign-in code delivery failed: %s", type(exc).__name__)

    async def close(self) -> None:
        """Stop accepting new deliveries and cancel any tasks still running."""
        self._closed = True
        pending = tuple(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    async def _end_quietly(self, token: str) -> None:
        try:
            outcome = await self._opener.end_session(token)
            if outcome.status is not OutcomeStatus.COMPLETE:
                log.error("ending unrecorded session failed: %s", outcome.status.value)
        except Exception as exc:  # noqa: BLE001 — never leak token
            log.error("ending unrecorded session raised: %s", type(exc).__name__)

    async def redeem(
        self, *, challenge_id: str, code: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Verify the code, open a session, and record the account under lock.
        If recording fails or denies, end the session just opened before answering."""
        try:
            verified = await self._codes.verify_account(
                challenge_id=challenge_id,
                code=code,
                purpose="sign_in",
            )
        except OtpUnavailableError:
            return unavailable("code-check-unavailable"), None
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("sign-in code check failed: %s", type(exc).__name__)
            return unavailable("code-check-unavailable"), None

        if verified is None:
            return denied("invalid-code"), None

        method = _PLATFORM_METHODS.get(verified.account.platform)
        if method is None:
            return denied("unsupported-platform"), None

        open_outcome, opened = await self._opener.open_session(external_id=verified.person_id)
        if open_outcome.status is OutcomeStatus.DENIED:
            return denied("session-denied"), None
        if open_outcome.status is not OutcomeStatus.COMPLETE or opened is None:
            return unavailable("session-open-unavailable"), None
        if opened.session.external_id != verified.person_id:
            await self._end_quietly(opened.token)
            return unavailable("session-owner-mismatch"), None

        authentication = AccountAuthentication(
            issuer=SESSION_ISSUER,
            session_id=opened.session.session_id,
            account=verified.account,
            method=method,
            proof_issuer=CODE_ISSUER,
            authenticated_at=opened.session.authenticated_at,
            purpose="sign_in",
            binding=verified.binding,
        )
        try:
            recorded = await self._account_sessions.check(authentication)
        except Exception as exc:  # noqa: BLE001 — fail closed and end unrecorded session
            log.error("account session check failed: %s", type(exc).__name__)
            recorded = AuthenticationResult(Verdict.UNAVAILABLE)

        if recorded.verdict is not Verdict.ALLOWED:
            await self._end_quietly(opened.token)
            if recorded.verdict is Verdict.DENIED:
                return denied("account-check-denied"), None
            return unavailable("account-record-unavailable"), None

        return complete(), opened
