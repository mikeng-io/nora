"""Sign in at a platform that Nora asks herself which account somebody holds
(`docs/design/web/sign-in.md`). She resolves it in her binding store, and Kratos only opens the
session, as after a sign-in code.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from nora.domain.authentication import (
    AccountAuthentication,
    AuthenticationMethod,
    OpenedSession,
    SessionBinding,
)
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, OutcomeStatus, Verdict, complete, denied, unavailable
from nora.domain.managed_ports import BindingStore
from nora.people.app.account_session import open_for_account
from nora.people.app.authentication import SESSION_ISSUER, AccountSessions
from nora.people.app.proof_records import claim_first, claim_id
from nora.people.domain.provider_sign_in import AccountProvider
from nora.people.domain.sessions import SessionOpener

log = logging.getLogger("nora.people.account_sign_in")

#: How long a browser may stay at the platform. Its own ceremony says when it left.
_AWAY = timedelta(minutes=10)


def _now_utc() -> datetime:
    return datetime.now(UTC)


class AccountSignIn:
    """Begin and finish a sign-in at one platform. Nothing is kept in between: `key` makes the
    state, the nonce and the proof key from the ceremony that only the asking tab holds, so any
    copy of the door can finish what another began."""

    def __init__(
        self, *, provider: AccountProvider, method: AuthenticationMethod, key: bytes,
        bindings: BindingStore, opener: SessionOpener, account_sessions: AccountSessions,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        if not key:
            raise ValueError("a ceremony needs a key")
        self._provider = provider
        self._method = method
        self._key = key
        self._bindings = bindings
        self._opener = opener
        self._account_sessions = account_sessions
        self._clock = clock

    def _made(self, what: str, ceremony: str) -> str:
        return hmac.new(self._key, f"{what}\x1f{ceremony}".encode(), hashlib.sha256).hexdigest()

    async def begin(self) -> tuple[Outcome, str | None, str | None]:
        """The ceremony the browser keeps and the platform's page it goes to; both name nobody."""
        ceremony = f"{secrets.token_hex(16)}.{int(self._clock().timestamp())}"
        proof = hashlib.sha256(self._made("verifier", ceremony).encode()).digest()
        return complete(), ceremony, self._provider.page(
            state=self._made("state", ceremony), nonce=self._made("nonce", ceremony),
            challenge=base64.urlsafe_b64encode(proof).rstrip(b"=").decode())

    def _fits(self, ceremony: str, state: str) -> bool:
        """Whether this door began `ceremony` with `state`, and not too long ago."""
        if not hmac.compare_digest(self._made("state", ceremony).encode(), state.encode()):
            return False
        began = datetime.fromtimestamp(int(ceremony.rpartition(".")[2]), UTC)
        return self._clock() - began <= _AWAY

    async def finish(
        self, *, ceremony: str, code: str, state: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session for the person whose account the platform confirmed. Every refusal is
        one word: an unknown account, somebody suspended, an old or used answer, another's."""
        if not self._fits(ceremony, state):
            return denied("refused"), None
        outcome, account = await self._provider.account(
            code=code, verifier=self._made("verifier", ceremony),
            nonce=self._made("nonce", ceremony))
        if account is None:
            return outcome, None
        verdict, binding = await self._holder(account)
        if binding is None:
            return denied("refused") if verdict is Verdict.DENIED else unavailable(
                "holder-unread"), None
        try:
            if not await claim_first(self._bindings, claim_id("provider", ceremony)):
                return denied("refused"), None
        except Exception as exc:  # noqa: BLE001 — unread is never unused; its words may name somebody
            log.error("a used answer could not be told: %s", type(exc).__name__)
            return unavailable("claim-unread"), None
        outcome, opened = await open_for_account(
            opener=self._opener, account_sessions=self._account_sessions, account=account,
            binding=binding, method=self._method, proof_issuer=self._provider.issuer)
        return denied("refused") if outcome.status is OutcomeStatus.DENIED else outcome, opened

    async def _holder(self, account: Identifier) -> tuple[Verdict, SessionBinding | None]:
        """Who holds `account` now, recording nothing."""
        result = await self._account_sessions.check(AccountAuthentication(
            issuer=SESSION_ISSUER, session_id="", account=account, method=self._method,
            proof_issuer=self._provider.issuer, authenticated_at=self._clock(),
            purpose="session", binding=None))
        return result.verdict, None if result.principal is None else result.principal.binding
