"""Sign somebody in to an app that Discord shows, by the note Discord signed
(docs/design/web/sign-in.md, «Inside Discord»)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from nora.domain.api import Caller, CallerKind
from nora.domain.authentication import App, AppRequest, SessionBinding, SignedNote
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, OutcomeStatus, Verdict, denied, unavailable
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import AccountSessions
from nora.people.app.client_sign_in import (
    NOT_THE_ENTRY,
    InAUnit,
    answer_login,
    describe_consent,
)
from nora.people.domain.app_sign_in import IssuerWalk, NoteReader, OpenWalk
from nora.people.domain.sessions import Issuer

log = logging.getLogger("nora.people.app_sign_in")

#: How long the whole way through the issuer may take.
WALK_SECONDS = 10.0


class AppSignIn:
    """Give an app the code its browser would have come back with, for the person who holds the
    account a note proves. The issuer is asked and answered as for a browser."""

    def __init__(
        self, *, apps: Sequence[App], read_note: NoteReader, accounts: AccountSessions,
        bindings: BindingStore, issuer: Issuer, open_walk: OpenWalk, in_a_unit: InAUnit,
    ) -> None:
        self._apps = {app.client_id: app for app in apps}
        self._read_note = read_note
        self._accounts = accounts
        self._bindings = bindings
        self._issuer = issuer
        self._open_walk = open_walk
        self._in_a_unit = in_a_unit

    async def code(self, asked: AppRequest, note: SignedNote) -> tuple[Outcome, str | None]:
        """The code for `asked`; denied for whatever does not fit, unavailable for what could not
        be read. What whoever runs Nora has to mend is logged by the app's id, and nobody's note."""
        app = self._apps.get(asked.client_id)
        if app is None or app.discord is None or asked.redirect_url != app.redirect_url:
            return denied("not-its-request"), None
        account = self._read_note(note, app, datetime.now(UTC))
        if account is None:
            return denied("note"), None
        try:
            outcome, code = await self._for_holder(app, asked, account)
        except Exception as exc:  # noqa: BLE001 — only its kind is said: its words may name somebody
            outcome, code = unavailable(type(exc).__name__), None
        if outcome.status is OutcomeStatus.UNAVAILABLE:
            log.error("sign-in to the app %s is unavailable: %s", app.client_id, outcome.detail)
        elif outcome.detail == NOT_THE_ENTRY:
            log.error("sign-in to the app %s is refused: its client at the issuer is not what "
                      "[api.apps] says", app.client_id)
        return outcome, code

    async def _for_holder(
        self, app: App, asked: AppRequest, account: Identifier,
    ) -> tuple[Outcome, str | None]:
        verdict, holder = await self._accounts.holder(account)
        if holder is None:
            return _refusal(verdict), None
        try:
            async with asyncio.timeout(WALK_SECONDS), self._open_walk(app) as walk:
                return await self._through(walk, app, asked, account, holder)
        except TimeoutError:
            return unavailable("issuer-slow"), None

    async def _through(
        self, walk: IssuerWalk, app: App, asked: AppRequest, account: Identifier,
        holder: SessionBinding,
    ) -> tuple[Outcome, str | None]:
        caller = Caller(kind=CallerKind.PERSON, person_id=holder.person_id)
        outcome, challenge = await walk.begin(asked)
        if challenge is None:
            return outcome, None
        answered = await answer_login(caller, challenge=challenge, issuer=self._issuer)
        if answered.redirect_to is None:
            return answered.outcome, None
        outcome, challenge = await walk.to_consent(answered.redirect_to)
        if challenge is None:
            return outcome, None
        # The consent page's own request would establish anew who is asking.
        verdict, still = await self._accounts.holder(account)
        if still is None:
            return _refusal(verdict), None
        if still != holder:
            return denied("holder-changed"), None
        answered = await describe_consent(
            caller, challenge=challenge, issuer=self._issuer, bindings=self._bindings,
            in_a_unit=self._in_a_unit, apps=(app,))
        if answered.asked is not None:  # a client sign-in, which only a person approves
            return denied(NOT_THE_ENTRY), None
        if answered.redirect_to is None:
            return answered.outcome, None
        return await walk.to_app(answered.redirect_to)


def _refusal(verdict: Verdict) -> Outcome:
    return denied("no-holder") if verdict is Verdict.DENIED else unavailable("holder-unread")
