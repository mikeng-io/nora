"""Open a session for whoever holds an account whose proof Nora checked herself."""

from __future__ import annotations

import logging

from nora.domain.authentication import (
    AccountAuthentication,
    AuthenticationMethod,
    OpenedSession,
    SessionBinding,
)
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, OutcomeStatus, Verdict, complete, denied, unavailable
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import (
    SESSION_ISSUER,
    AccountSessions,
    authentication_id,
)
from nora.people.domain.sessions import SessionOpener

log = logging.getLogger("nora.people.account_session")


async def open_for_account(
    *, opener: SessionOpener, account_sessions: AccountSessions, account: Identifier,
    binding: SessionBinding, method: AuthenticationMethod, proof_issuer: str,
) -> tuple[Outcome, OpenedSession | None]:
    """Have Kratos open a session for the person of `binding`, and record the account under lock.
    If recording fails or denies, end the session just opened before answering."""
    outcome, opened = await opener.open_session(external_id=binding.person_id)
    if outcome.status is OutcomeStatus.DENIED:
        return denied("session-denied"), None
    if outcome.status is not OutcomeStatus.COMPLETE or opened is None:
        return unavailable("session-open-unavailable"), None
    recorded = False
    try:
        if opened.session.external_id != binding.person_id:
            return unavailable("session-owner-mismatch"), None
        result = await account_sessions.check(AccountAuthentication(
            issuer=SESSION_ISSUER, session_id=opened.session.session_id, account=account,
            method=method, proof_issuer=proof_issuer,
            authenticated_at=opened.session.authenticated_at, purpose="sign_in",
            binding=binding))
        if result.verdict is Verdict.DENIED:
            return denied("account-check-denied"), None
        if result.verdict is not Verdict.ALLOWED:
            return unavailable("account-record-unavailable"), None
        recorded = True
        return complete(), opened
    finally:
        if not recorded:  # a cancelled request included
            await _end_quietly(opener, opened.token)


async def opened_at_telegram(bindings: BindingStore, session_id: str) -> bool:
    """Whether Nora recorded that Telegram's own sign-in opened this session."""
    record = await bindings.operation(authentication_id(SESSION_ISSUER, session_id))
    return record is not None and record.snapshot["authentication"]["method"] == "telegram_oidc"


async def _end_quietly(opener: SessionOpener, token: str) -> None:
    try:
        outcome = await opener.end_session(token)
        if outcome.status is not OutcomeStatus.COMPLETE:
            log.error("ending unrecorded session failed: %s", outcome.status.value)
    except Exception as exc:  # noqa: BLE001 — never leak token
        log.error("ending unrecorded session raised: %s", type(exc).__name__)
