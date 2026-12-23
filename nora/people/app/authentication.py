"""Revalidate an account-exact login and its retained identity/binding revision."""

import hashlib
import json
import logging
from dataclasses import asdict
from types import MappingProxyType

from nora.domain.api import SERVICE_CREDENTIAL_PREFIX, Caller, CallerKind
from nora.domain.authentication import (
    AccountAuthentication,
    Approval,
    AuthenticatedPrincipal,
    AuthenticationResult,
    ClientSignIn,
    PersonSession,
    RoomAuthentication,
    SessionBinding,
)
from nora.domain.managed import (
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.people.domain.sessions import Issuer, SessionAuthority

log = logging.getLogger("nora.people.authentication")


class PersonAuthenticationError(RuntimeError):
    """Raised when a person's session or binding state cannot be checked."""


async def active_canonical_person(
    bindings: BindingStore, person_id: str
) -> tuple[Verdict, ManagedPerson | None]:
    """Verify `person_id` is canonical, unheld and active in the binding store. A person the store
    does not hold is `unknown_scope`, apart from one whose state cannot be relied on."""
    canonical = await bindings.canonical_person(person_id)
    if canonical is None:
        return Verdict.UNKNOWN_SCOPE, None
    if canonical != person_id:
        return Verdict.UNAVAILABLE, None
    if await bindings.identity_held(canonical) is not False:
        return Verdict.UNAVAILABLE, None
    person = await bindings.person(canonical)
    # The store follows a merge on every read, so one since the first read answers as the survivor.
    if person is None or person.person_id != person_id:
        return Verdict.UNAVAILABLE, None
    if person.lifecycle is not PersonLifecycle.ACTIVE:
        return Verdict.DENIED, None
    return Verdict.ALLOWED, person


def _valid_session_token(token: str | None) -> str | None:
    """Return a non-empty session token with no whitespace or control characters, else None."""
    if not token or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        return None
    return token


def bearer_token(authorization: str | None) -> str | None:
    """Extract a non-empty bearer token with no whitespace or control characters."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    return _valid_session_token(authorization[len("Bearer ") :])


async def identify_person_token(
    token: str | None,
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
) -> Caller | None:
    """Identify an active canonical person from a raw session token (cookie or bearer). Nobody
    Nora holds, someone suspended or a service's credential, never passed on, is `None`; what
    could not be checked raises so the door answers unavailable rather than refused."""
    valid = _valid_session_token(token)
    if valid is None or valid.startswith(SERVICE_CREDENTIAL_PREFIX):
        return None
    outcome, session = await sessions.whoami(valid)
    if outcome.status is OutcomeStatus.DENIED:
        return None
    if outcome.status is not OutcomeStatus.COMPLETE or session is None:
        raise PersonAuthenticationError("session check unavailable")
    if not session.active:
        return None
    return await person_caller(session.external_id, session_id=session.session_id,
                               bindings=bindings)


async def person_caller(
    external_id: str | None, *, session_id: str | None, bindings: BindingStore,
    approval: Approval | None = None,
) -> Caller | None:
    """The person caller a live credential proves, within `approval` for a client sign-in's:
    `None` for nobody Nora holds or someone suspended; raises when that cannot be checked."""
    if not external_id or not external_id.strip():
        return None
    verdict, person = await active_canonical_person(bindings, external_id)
    if verdict in (Verdict.DENIED, Verdict.UNKNOWN_SCOPE):
        return None
    if verdict is not Verdict.ALLOWED or person is None:
        raise PersonAuthenticationError("person binding check unavailable")
    return Caller(
        kind=CallerKind.PERSON, person_id=person.person_id, session_id=session_id,
        client_sign_in_id=None if approval is None else approval.sign_in_id,
        kinds=None if approval is None else approval.kinds)


async def identify_person(
    authorization: str | None,
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
) -> Caller | None:
    """Identify an active canonical person from a bearer session credential."""
    return await identify_person_token(
        bearer_token(authorization),
        bindings=bindings,
        sessions=sessions,
    )


async def live_client_sign_ins(
    person_id: str, *, bindings: BindingStore, issuer: Issuer,
) -> tuple[Outcome, tuple[ClientSignIn, ...] | None]:
    """The client sign-ins this person approved and Nora has not ended since, whatever the issuer
    still holds."""
    outcome, held = await issuer.client_sign_ins(subject=person_id)
    if outcome.status is not OutcomeStatus.COMPLETE or held is None:
        return unavailable(outcome.detail or "client-sign-ins-unavailable"), None
    ended = await bindings.client_sign_ins_ended(person_id)
    return complete(), tuple(item for item in held if item.approval.ended == ended)


async def list_own_sessions(
    caller: Caller,
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    issuer: Issuer | None = None,
) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
    """List active sessions belonging only to the authenticated person caller. The caller is checked
    again after the read: access that ended meanwhile withholds the answer. `issuer` answers that
    for a caller asking through a client sign-in."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return unavailable("non-person-caller"), None
    outcome, found = await sessions.list_sessions(external_id=caller.person_id)
    if outcome.status is not OutcomeStatus.COMPLETE or found is None:
        return unavailable(outcome.detail or "sessions-unavailable"), None
    if any(item.external_id != caller.person_id for item in found):
        return unavailable("session-owner-mismatch"), None
    live = tuple(item for item in found if item.active)
    if caller.client_sign_in_id is None:
        still_live = any(item.session_id == caller.session_id for item in live)
    else:
        if issuer is None:
            return unavailable("no-issuer"), None
        outcome, held = await live_client_sign_ins(
            caller.person_id, bindings=bindings, issuer=issuer)
        if held is None:
            return outcome, None
        still_live = any(item.approval.sign_in_id == caller.client_sign_in_id for item in held)
    if not still_live:
        return unavailable("asking-session-ended"), None
    verdict, _ = await active_canonical_person(bindings, caller.person_id)
    if verdict is not Verdict.ALLOWED:
        return unavailable("caller-changed"), None
    return complete(), live


class AccountSessions:
    def __init__(self, bindings: BindingStore, registry: IdentityRegistry) -> None:
        self._bindings = bindings
        self._registry = registry

    async def check(
        self, authentication: AccountAuthentication | RoomAuthentication
    ) -> AuthenticationResult:
        try:
            if authentication.purpose == "sign_in":
                async with self._bindings.mutation():
                    return await self._check(authentication)
            return await self._check(authentication)
        except Exception as error:  # noqa: BLE001 — an unreadable authority never authenticates
            log.error("managed session unavailable: %s", type(error).__name__)
            return AuthenticationResult(Verdict.UNAVAILABLE)

    async def _check(
        self, authentication: AccountAuthentication | RoomAuthentication
    ) -> AuthenticationResult:
        account = await self._bindings.record_for(account=authentication.account)
        if account is None:
            return AuthenticationResult(Verdict.DENIED)
        verdict, person = await active_canonical_person(self._bindings, account.person_id)
        if verdict is Verdict.UNKNOWN_SCOPE:  # an account bound to nobody is a fault, not a refusal
            return AuthenticationResult(Verdict.UNAVAILABLE)
        if verdict is not Verdict.ALLOWED or person is None:
            return AuthenticationResult(verdict)
        canonical = person.person_id
        identity = await self._registry.identity_state(external_id=canonical)
        if identity.verdict is not Verdict.ALLOWED:
            return AuthenticationResult(Verdict.DENIED if identity.verdict is Verdict.DENIED
                                        else Verdict.UNAVAILABLE)
        binding = SessionBinding(canonical, str(person.revision), account.account_id,
                                 str(account.revision))
        if authentication.binding is not None and authentication.binding != binding:
            return AuthenticationResult(Verdict.DENIED)
        if authentication.purpose == "sign_in" and isinstance(
            authentication, AccountAuthentication
        ):
            verdict = await self._capture(authentication, binding)
            if verdict is not Verdict.ALLOWED:
                return AuthenticationResult(verdict)
        return AuthenticationResult(Verdict.ALLOWED,
            AuthenticatedPrincipal(authentication, binding, person.display_name))

    async def _capture(
        self, authentication: AccountAuthentication, binding: SessionBinding,
    ) -> Verdict:
        identity = json.dumps([authentication.issuer, authentication.session_id])
        operation_id = "authentication:" + hashlib.sha256(identity.encode()).hexdigest()
        evidence = {"issuer": authentication.issuer, "session_id": authentication.session_id,
                    "account": asdict(authentication.account), "method": authentication.method,
                    "proof_issuer": authentication.proof_issuer,
                    "authenticated_at": authentication.authenticated_at.isoformat()}
        snapshot = {"authentication": evidence, "binding": asdict(binding)}
        recorded = await self._bindings.operation(operation_id)
        if recorded is not None:
            valid = (recorded.kind == "authentication-session"
                     and recorded.state is OperationJournalState.COMPLETE
                     and recorded.snapshot == snapshot)
            return Verdict.ALLOWED if valid else Verdict.DENIED
        outcome = await self._bindings.record_operation(OperationRecord(
            operation_id, "authentication-session", OperationJournalState.COMPLETE,
            MappingProxyType({}), snapshot=MappingProxyType(snapshot),
        ))
        return Verdict.ALLOWED if outcome.status is OutcomeStatus.COMPLETE else Verdict.UNAVAILABLE
