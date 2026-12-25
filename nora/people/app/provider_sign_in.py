"""Sign in at a platform's own page (`docs/design/web/sign-in.md`).

Kratos asks the provider which account it is and opens the session. Nora gives Kratos the
accounts her binding store holds, and keeps a session only once her own store agrees. A platform
that Kratos cannot read an account from, Nora asks herself (`AccountSignIn`).
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import logging
import secrets
from collections.abc import Coroutine, Mapping, Sequence
from types import MappingProxyType
from typing import Any
from urllib.parse import parse_qs, urlsplit

from nora.domain.authentication import (
    HELD_BY_ANOTHER,
    PROVIDER_NOT_CONFIGURED,
    AccountAuthentication,
    OpenedSession,
    PersonSession,
    ProviderAccounts,
    ProviderFlow,
    SessionCodes,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.account_sign_in import AccountSignIn
from nora.people.app.authentication import AccountSessions
from nora.people.app.sign_in import SESSION_ISSUER
from nora.people.domain.provider_sign_in import PROVIDER_METHODS, ProviderAuthority
from nora.people.domain.sessions import SessionAuthority, SessionOpener

log = logging.getLogger("nora.people.provider_sign_in")

#: How often the accounts are compared, so a new one signs in within a minute.
PROVIDE_SECONDS = 60.0
_NOBODY: ProviderAccounts = frozenset()
#: The waits before each try at ending a session nobody was given.
_END_WAITS = (0.0, 1.0, 5.0, 20.0)
_CLOSE_SECONDS = 5.0


class ProviderSignIn:
    """Begin and finish a sign-in at a platform, one of `providers` through Kratos or one that is
    `asked` by Nora herself, and keep Kratos's accounts Nora's."""

    def __init__(
        self, *, providers: Sequence[str], authority: ProviderAuthority,
        sessions: SessionAuthority, opener: SessionOpener, account_sessions: AccountSessions,
        bindings: BindingStore, portal_origin: str,
        asked: Mapping[str, AccountSignIn] = MappingProxyType({}),
    ) -> None:
        if unknown := set(providers) - set(PROVIDER_METHODS):
            raise ValueError(f"no sign-in at {sorted(unknown)}")
        self.providers = tuple(sorted({*providers, *asked}))
        self._at_kratos, self._asked = frozenset(providers), asked
        self._authority = authority
        self._sessions = sessions
        self._opener = opener
        self._account_sessions = account_sessions
        self._bindings = bindings
        self._portal_origin = portal_origin
        self._failing = False
        self._key = secrets.token_bytes(32)
        self._problems: dict[str, str] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    # ------------------------------------------------------------------ signing in

    async def begin(self, provider: str) -> tuple[Outcome, str | None, str | None]:
        """The ceremony the browser keeps and the provider's page it goes to; both name nobody."""
        if provider not in self.providers:
            return unavailable("not-offered"), None, None
        if provider in self._asked:
            return await self._asked[provider].begin()
        outcome, flow = await self._authority.begin(provider)
        if flow is None:
            if outcome.detail == PROVIDER_NOT_CONFIGURED:
                self._say(provider, "Kratos has no such provider")
            return outcome, None, None
        state = self._state_for_portal(flow)
        if state is None:
            self._say(provider, "it would not come back to the portal, or has no proof key")
            return unavailable("not-for-this-portal"), None, None
        self._say(provider, None)
        signed = self._signed(provider, flow.flow_id, flow.exchange_code, state)
        return complete(), ".".join((flow.flow_id, flow.exchange_code, signed)), flow.url

    def _say(self, provider: str, problem: str | None) -> None:
        """Log what a setting has to mend once, however often somebody tries, and its end."""
        if self._problems.get(provider) == problem:
            return
        if problem is None:
            del self._problems[provider]
            log.info("sign-in at %s is offered again", provider)
        else:
            self._problems[provider] = problem
            log.warning("sign-in at %s is unavailable: %s", provider, problem)

    def _signed(self, provider: str, flow_id: str, exchange_code: str, state: str) -> str:
        """What binds a ceremony's parts to its state; only this door can make one."""
        said = "\x1f".join((provider, flow_id, exchange_code, state))
        return hmac.new(self._key, said.encode(), hashlib.sha256).hexdigest()

    def _state_for_portal(self, flow: ProviderFlow) -> str | None:
        """The flow's state, or None when it would not come back to the portal alone."""
        # Without the proof key, a code taken from somebody else would fit this flow too.
        query = parse_qs(urlsplit(flow.url).query)
        back, state = query.get("redirect_uri", []), query.get("state", [])
        if (len(back) != 1 or len(state) != 1 or not query.get("code_challenge")
                or query.get("code_challenge_method") != ["S256"]):
            return None
        parts = urlsplit(back[0])
        return state[0] if f"{parts.scheme}://{parts.netloc}" == self._portal_origin else None

    async def finish(
        self, provider: str, *, ceremony: str, code: str, state: str,
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session for the person whose account the provider confirmed. Every refusal is
        one word: an unknown account, somebody suspended, an old or used answer, another's."""
        if provider not in self.providers or self._closed:
            return unavailable("not-offered"), None
        if provider in self._asked:
            return await self._asked[provider].finish(ceremony=ceremony, code=code, state=state)
        parts = ceremony.split(".")
        if len(parts) != 3 or not hmac.compare_digest(
                parts[2], self._signed(provider, parts[0], parts[1], state)):
            return denied("refused"), None
        # It runs to its end even when the request does not, so no session is left behind.
        opening = self._start(self._open(
            provider, flow_id=parts[0], exchange_code=parts[1], code=code, state=state))
        try:
            outcome, opened, _ = await asyncio.shield(opening)
        except asyncio.CancelledError:
            self._start(self._abandon(opening))
            raise
        return outcome, opened

    async def _open(
        self, provider: str, *, flow_id: str, exchange_code: str, code: str, state: str,
    ) -> tuple[Outcome, OpenedSession | None, SessionCodes | None]:
        outcome, return_code = await self._authority.answer(
            flow_id=flow_id, code=code, state=state)
        if return_code is None:
            return outcome, None, None
        codes = SessionCodes(exchange_code, return_code)
        outcome, token = await self._authority.session_token(codes)
        if token is None:  # Kratos opened it all the same
            self._start(self._end(codes))
            return outcome, None, None
        kept = False
        try:
            outcome, session = await self._sessions.whoami(token)
            if session is None:
                return outcome, None, None
            outcome = await self._record(provider, session)
            if outcome.status is not OutcomeStatus.COMPLETE:
                return outcome, None, None
            kept = True
            return complete(), OpenedSession(token=token, session=session), codes
        finally:
            if not kept:
                ended = await self._opener.end_session(token)
                if ended.status is OutcomeStatus.UNAVAILABLE:
                    self._start(self._end(codes))

    def _start(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work, context=contextvars.Context())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _abandon(self, opening: asyncio.Task[Any]) -> None:
        """End the session of a sign-in whose request was cut off."""
        await asyncio.wait((opening,))
        if opening.cancelled() or opening.exception() is not None:
            return  # it ended its own
        _, _, codes = opening.result()
        if codes is not None:
            await self._end(codes)

    async def _end(self, codes: SessionCodes) -> None:
        """End a session nobody was given, trying again while Kratos does not answer."""
        for wait in _END_WAITS:
            await asyncio.sleep(wait)
            outcome, token = await self._authority.session_token(codes)
            if token is not None:
                outcome = await self._opener.end_session(token)
            if outcome.status is not OutcomeStatus.UNAVAILABLE:
                return
        log.error("a session opened for a refused sign-in could not be ended")

    async def close(self) -> None:
        """Take no more, and let sign-ins under way end their sessions for a few seconds."""
        self._closed = True
        loop = asyncio.get_running_loop()
        until = loop.time() + _CLOSE_SECONDS
        while self._tasks and loop.time() < until:  # one that ends may start another
            await asyncio.wait(tuple(self._tasks), timeout=until - loop.time())
        late = tuple(self._tasks)
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)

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
        while self._at_kratos:
            await self.provide()
            await asyncio.sleep(interval)

    async def provide(self) -> bool:
        """Make the accounts that sign people in at Kratos the ones the binding store holds;
        whether it is done. A change that fails is tried again the next time."""
        if not self._at_kratos:
            return True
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
        for person_id, identity in sorted(held.items()):
            if identity.accounts - wanted.get(person_id, _NOBODY):
                outcome = await self._set(
                    person_id, identity.identity_id, keep=identity.accounts)
                done &= outcome.status is OutcomeStatus.COMPLETE
        for person_id, accounts in sorted(wanted.items()):
            found = held.get(person_id)
            if found is None:
                done = False  # Kratos does not know this person yet
            elif new := accounts - found.accounts:
                done &= await self._hand_over(person_id, found.identity_id, new)
        return done

    async def _hand_over(self, person_id: str, identity_id: str, new: ProviderAccounts) -> bool:
        """Set this person's accounts; whoever registered at Kratos with one makes way for it."""
        outcome = await self._set(person_id, identity_id)
        if outcome.detail == HELD_BY_ANOTHER:
            for provider, account in sorted(new):
                await self._authority.remove_stranger(provider, account)
            outcome = await self._set(person_id, identity_id)
        return outcome.status is OutcomeStatus.COMPLETE

    async def _set(
        self, person_id: str, identity_id: str, *, keep: ProviderAccounts | None = None,
    ) -> Outcome:
        # Kratos writes an identity whole, so this must not run beside a suspension. What the
        # person holds is read here, because it may have changed since the comparison.
        async with self._bindings.mutation():
            accounts = await self._held_by(person_id)
            if keep is not None:
                accounts &= keep
            elif not accounts:
                return complete()  # it ended meanwhile; the next comparison takes away the rest
            return await self._authority.replace_accounts(
                identity_id, person_id=person_id, accounts=accounts)

    async def _held_by(self, person_id: str) -> ProviderAccounts:
        """This person's accounts; none when they are suspended or are another person now."""
        person = await self._bindings.person(person_id)
        if (person is None or person.person_id != person_id
                or person.lifecycle is not PersonLifecycle.ACTIVE):
            return _NOBODY
        return frozenset(
            (identifier.platform, identifier.value)
            for account in await self._bindings.accounts_for(person_id)
            for identifier in account.identifiers
            if identifier.platform in self._at_kratos and identifier.kind == "user_id")

    async def _wanted(self) -> Mapping[str, ProviderAccounts]:
        """The accounts of everybody active, by person."""
        wanted: dict[str, set[tuple[str, str]]] = {}
        for provider in sorted(self._at_kratos):
            for account in await self._bindings.accounts_on(provider):
                for identifier in account.identifiers:
                    if identifier.kind == "user_id":
                        wanted.setdefault(account.person_id, set()).add(
                            (provider, identifier.value))
        return {person_id: frozenset(accounts) for person_id, accounts in wanted.items()}
