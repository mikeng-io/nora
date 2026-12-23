"""Sign in at a platform's own page (`docs/design/web/sign-in.md`).

Kratos asks the provider which account it is and opens the session. Nora gives Kratos the
accounts her binding store holds, and keeps a session only once her own store agrees.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from collections.abc import Mapping, Sequence
from urllib.parse import parse_qs, urlsplit

from nora.domain.authentication import (
    AccountAuthentication,
    OpenedSession,
    PersonSession,
    ProviderAccounts,
    ProviderFlow,
)
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, OutcomeStatus, Verdict, complete, denied, unavailable
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import AccountSessions
from nora.people.app.sign_in import SESSION_ISSUER
from nora.people.domain.provider_sign_in import PROVIDER_METHODS, ProviderAuthority
from nora.people.domain.sessions import SessionAuthority, SessionOpener

log = logging.getLogger("nora.people.provider_sign_in")

#: How often the accounts are compared, so a new one signs in within a minute.
PROVIDE_SECONDS = 60.0
_NOBODY: ProviderAccounts = frozenset()


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


class ProviderSignIn:
    """Begin and finish a sign-in at one of `providers`, and keep Kratos's accounts Nora's."""

    def __init__(
        self, *, providers: Sequence[str], authority: ProviderAuthority,
        sessions: SessionAuthority, opener: SessionOpener, account_sessions: AccountSessions,
        bindings: BindingStore, portal_origin: str,
    ) -> None:
        if unknown := set(providers) - set(PROVIDER_METHODS):
            raise ValueError(f"no sign-in at {sorted(unknown)}")
        self.providers = tuple(sorted(providers))
        self._authority = authority
        self._sessions = sessions
        self._opener = opener
        self._account_sessions = account_sessions
        self._bindings = bindings
        self._portal_origin = portal_origin
        self._failing = False

    # ------------------------------------------------------------------ signing in

    async def begin(self, provider: str) -> tuple[Outcome, str | None, str | None]:
        """The ceremony the browser keeps and the provider's page it goes to; both name nobody."""
        if provider not in self.providers:
            return unavailable("not-offered"), None, None
        outcome, flow = await self._authority.begin(provider)
        if flow is None:
            return outcome, None, None
        state = self._state_for_portal(flow)
        if state is None:
            log.error("sign-in at %s is unavailable: it would not come back to the portal",
                      provider)
            return unavailable("not-for-this-portal"), None, None
        # The ceremony carries the state's digest, so only the answer to this one can finish it.
        return complete(), ".".join((flow.flow_id, flow.exchange_code, _digest(state))), flow.url

    def _state_for_portal(self, flow: ProviderFlow) -> str | None:
        """The flow's state, or None when the provider would send the browser anywhere else."""
        query = parse_qs(urlsplit(flow.url).query)
        back, state = query.get("redirect_uri", []), query.get("state", [])
        if len(back) != 1 or len(state) != 1:
            return None
        parts = urlsplit(back[0])
        return state[0] if f"{parts.scheme}://{parts.netloc}" == self._portal_origin else None

    async def finish(
        self, provider: str, *, ceremony: str, code: str, state: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session for the person whose account the provider confirmed. Every refusal is
        one word: an unknown account, somebody suspended, an old or used answer, another's."""
        if provider not in self.providers:
            return unavailable("not-offered"), None
        parts = ceremony.split(".")
        if len(parts) != 3 or not hmac.compare_digest(parts[2], _digest(state)):
            return denied("refused"), None
        outcome, token = await self._authority.finish(
            provider, flow_id=parts[0], exchange_code=parts[1], code=code, state=state)
        if token is None:
            return outcome, None
        kept = False
        try:
            outcome, session = await self._sessions.whoami(token)
            if session is None:
                return outcome, None
            outcome = await self._record(provider, session)
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome, None
            kept = True
            return complete(), OpenedSession(token=token, session=session)
        finally:
            if not kept:  # a cancelled request included
                ended = await self._opener.end_session(token)
                if ended.status is not OutcomeStatus.COMPLETE:
                    log.error("ending a refused session failed: %s", ended.status.value)

    async def _record(self, provider: str, session: PersonSession) -> Outcome:
        """Check the session against the binding store, and record its account when it is known."""
        person_id = session.external_id
        if not person_id:
            log.error("a sign-in at %s opened a session for nobody Nora admitted; Kratos must "
                      "not let anybody register", provider)
            return denied("refused")
        outcome, held = await self._authority.accounts_of(person_id)
        if held is None:
            return outcome if outcome.status is OutcomeStatus.DENIED else unavailable(
                "accounts-unread")
        accounts = sorted(value for name, value in held.accounts if name == provider)
        if not accounts or held.changed_at is None or held.changed_at > session.authenticated_at:
            return unavailable("accounts-changed")  # it may have been one that is gone since
        # Kratos names the provider, not the account: of several, each must still be this person's,
        # and none is recorded, so the session proves no one of them.
        for value in accounts:
            result = await self._account_sessions.check(AccountAuthentication(
                issuer=SESSION_ISSUER, session_id=session.session_id,
                account=Identifier(provider, "user_id", value),
                method=PROVIDER_METHODS[provider], proof_issuer=SESSION_ISSUER,
                authenticated_at=session.authenticated_at,
                purpose="sign_in" if len(accounts) == 1 else "session", binding=None))
            if result.verdict is Verdict.DENIED:
                return denied("refused")
            if result.verdict is not Verdict.ALLOWED or result.principal is None:
                return unavailable("account-check-unavailable")
            if result.principal.binding.person_id != person_id:
                return denied("refused")
        return complete()

    # ------------------------------------------------------------------ the accounts

    async def run(self, interval: float = PROVIDE_SECONDS) -> None:
        """Give Kratos the accounts now and again every `interval` seconds, until cancelled."""
        while self.providers:
            await self.provide()
            await asyncio.sleep(interval)

    async def provide(self) -> bool:
        """Make the accounts that sign people in at Kratos the ones the binding store holds;
        whether it is done. A change that fails is tried again the next time."""
        try:
            done = await self._provide()
        except Exception as exc:  # noqa: BLE001 — the loop outlives a store that is down
            log.debug("provider accounts not compared: %s", type(exc).__name__)
            done = False
        if done is self._failing:  # said once when it fails, and once when it is done again
            self._failing = not done
            if done:
                log.info("provider accounts are provided again")
            else:
                log.warning("provider accounts could not all be provided to Kratos")
        return done

    async def _provide(self) -> bool:
        _, held = await self._authority.all_accounts()
        if held is None:
            return False
        wanted = await self._wanted()
        done = True
        # What somebody no longer holds goes first: Kratos lets one account sign in one person.
        for person_id in sorted(held):
            if held[person_id] - wanted.get(person_id, _NOBODY):
                done &= await self._set(person_id, keep=held[person_id])
        for person_id in sorted(wanted):
            if wanted[person_id] - held.get(person_id, _NOBODY):
                done &= await self._set(person_id)
        return done

    async def _set(self, person_id: str, *, keep: ProviderAccounts | None = None) -> bool:
        # Kratos writes an identity whole, so this must not run beside a suspension.
        async with self._bindings.mutation():
            accounts = (await self._wanted()).get(person_id, _NOBODY)
            if keep is not None:
                accounts &= keep
            outcome = await self._authority.set_accounts(person_id, accounts)
        return outcome.status is OutcomeStatus.COMPLETE

    async def _wanted(self) -> Mapping[str, ProviderAccounts]:
        """The accounts of everybody active, by person."""
        wanted: dict[str, set[tuple[str, str]]] = {}
        for provider in self.providers:
            for account in await self._bindings.accounts_on(provider):
                for identifier in account.identifiers:
                    if identifier.kind == "user_id":
                        wanted.setdefault(account.person_id, set()).add(
                            (provider, identifier.value))
        return {person_id: frozenset(accounts) for person_id, accounts in wanted.items()}
