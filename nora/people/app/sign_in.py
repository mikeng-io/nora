"""Sign in with a one-time code Nora sends to a person's own chat account."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from collections.abc import Awaitable, Callable, Collection

from nora.domain.authentication import (
    AccountAuthentication,
    AuthenticationMethod,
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
from nora.domain.otp_account import CODE_ISSUER, VerifiedAccountCode
from nora.people.app.authentication import SESSION_ISSUER as SESSION_ISSUER
from nora.people.app.authentication import AccountSessions
from nora.people.domain.sessions import SessionOpener, SignInCodes

log = logging.getLogger("nora.people.sign_in")

_PLATFORM_METHODS: dict[str, AuthenticationMethod] = {
    "signal": "signal_code",
    "whatsapp": "whatsapp_code",
}
#: One look at what works serves everybody who asks meanwhile, so one that hangs is given up.
_LOOK_SECONDS = 5.0


class CodeSignIn:
    """Coordinate sign-in code requests (recorded in the background, bounded, through `requests`
    when they have their own way to the database) and code redemption (verify code -> open Kratos
    session -> record account binding, or end the session)."""

    def __init__(
        self,
        *,
        codes: SignInCodes,
        opener: SessionOpener,
        account_sessions: AccountSessions,
        platforms: Collection[str],
        well: Callable[[], Awaitable[Collection[str]]],
        well_for_seconds: float = 3.0,
        max_in_flight: int = 32,
        requests: SignInCodes | None = None,
    ) -> None:
        """`platforms` are those this installation has, `well` the ones that work right now, asked
        again after `well_for_seconds`: anybody may ask, and that must not load the database."""
        if not (codes.managed and (requests is None or requests.managed)):
            raise ValueError("sign-in with a code requires managed identity")
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be at least 1")
        self._codes = codes
        self._requests = requests or codes
        self._opener = opener
        self._account_sessions = account_sessions
        self.platforms = tuple(name for name in _PLATFORM_METHODS if name in platforms)
        self._well, self._well_for = well, well_for_seconds
        self._well_known: tuple[float, tuple[str, ...]] | None = None
        self._well_asked = asyncio.Lock()
        self._max_in_flight = max_in_flight
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self._full = False  # said once when requests fill the queue, and once when it is empty

    async def sendable(self) -> tuple[str, ...]:
        """The platforms a code can go out on now; none while that cannot be read."""
        async with self._well_asked:
            clock = asyncio.get_running_loop().time
            if self._well_known is None or clock() >= self._well_known[0]:
                found = await self._ask_what_works()
                self._well_known = (clock() + self._well_for, found)
            return self._well_known[1]

    async def _ask_what_works(self) -> tuple[str, ...]:
        try:
            async with asyncio.timeout(_LOOK_SECONDS):
                well = await self._well()
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("where a sign-in code can go is unread: %s", type(exc).__name__)
            return ()
        return tuple(name for name in self.platforms if name in well)

    async def request_code(self, *, platform: str, account: str) -> str | None:
        """Mint a challenge id and record the request on a bounded background task, or None when
        no code can go out there now. That is told before `account` is looked at, so it is the same
        for a known one and an unknown one."""
        if platform not in _PLATFORM_METHODS:
            raise ValueError(f"unsupported sign-in platform: {platform!r}")
        if not account or not account.strip():
            raise ValueError("sign-in account must not be blank")
        if platform not in await self.sendable():
            return None
        challenge_id = uuid.uuid4()
        if self._closed:
            return str(challenge_id)
        if len(self._tasks) >= self._max_in_flight:
            if not self._full:
                log.warning("sign-in code requests skipped: %d are being recorded",
                            self._max_in_flight)
            self._full = True
            return str(challenge_id)
        task: asyncio.Task[None] = asyncio.create_task(
            self._record(challenge_id=challenge_id, identifier=account, platform=platform),
            context=contextvars.Context(),
        )
        self._tasks.add(task)
        task.add_done_callback(self._recorded)
        return str(challenge_id)

    def _recorded(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if self._full and not self._tasks and not self._closed:
            self._full = False
            log.info("sign-in code requests taken again")

    async def _record(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str,
    ) -> None:
        try:
            await self._requests.record_request(
                challenge_id=challenge_id,
                identifier=identifier,
                platform=platform,
                purpose="sign_in",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — never leak account, challenge or code
            log.error("sign-in code request failed: %s", type(exc).__name__)

    async def close(self) -> None:
        """Stop accepting new requests and cancel any tasks still running."""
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

    async def check(
        self, *, challenge_id: str, code: str,
    ) -> tuple[Outcome, VerifiedAccountCode | None]:
        """Whose account answered with the code, which this uses up. It opens nothing."""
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

        return (denied("invalid-code"), None) if verified is None else (complete(), verified)

    async def redeem(
        self, *, challenge_id: str, code: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Verify the code, open a session, and record the account under lock.
        If recording fails or denies, end the session just opened before answering."""
        checked, verified = await self.check(challenge_id=challenge_id, code=code)
        if verified is None:
            return checked, None

        method = _PLATFORM_METHODS.get(verified.account.platform)
        if method is None:
            return denied("unsupported-platform"), None

        open_outcome, opened = await self._opener.open_session(external_id=verified.person_id)
        if open_outcome.status is OutcomeStatus.DENIED:
            return denied("session-denied"), None
        if open_outcome.status is not OutcomeStatus.COMPLETE or opened is None:
            return unavailable("session-open-unavailable"), None
        recorded = False
        try:
            if opened.session.external_id != verified.person_id:
                return unavailable("session-owner-mismatch"), None
            result = await self._account_sessions.check(AccountAuthentication(
                issuer=SESSION_ISSUER,
                session_id=opened.session.session_id,
                account=verified.account,
                method=method,
                proof_issuer=CODE_ISSUER,
                authenticated_at=opened.session.authenticated_at,
                purpose="sign_in",
                binding=verified.binding,
            ))
            if result.verdict is Verdict.DENIED:
                return denied("account-check-denied"), None
            if result.verdict is not Verdict.ALLOWED:
                return unavailable("account-record-unavailable"), None
            recorded = True
            return complete(), opened
        finally:
            if not recorded:  # a cancelled request included
                await self._end_quietly(opened.token)
