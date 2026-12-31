"""Client sign-ins and apps: the door's check of an issued token, and Nora's answers to the issuer.

Hydra knows no person: it asks who is signed in and for consent, and Nora answers from the browser's
session (docs/design/api/callers.md, «Client sign-in», «Apps»).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from types import MappingProxyType
from urllib.parse import urlsplit
from uuid import UUID

from nora.domain.api import Caller, CallerKind, MissingProof, OperationOutcome
from nora.domain.audit_log import Status, happened
from nora.domain.authentication import (
    App,
    Approval,
    ClientClass,
    ClientSignIn,
    ConsentRequest,
)
from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.values import parse_uuid
from nora.people.app.authentication import (
    PersonAuthenticationError,
    active_canonical_person,
    bearer_token,
    identify_person_token,
    list_own_sessions,
    live_client_sign_ins,
    person_caller,
)
from nora.people.domain.audit_kinds import CLIENT_APPROVED, CLIENT_USED
from nora.people.domain.sessions import Issuer, SessionAuthority

# Hydra prefixes its access tokens; a Kratos session token never carries this prefix.
ISSUED_TOKEN_PREFIX = "ory_at_"  # noqa: S105 — a prefix, not a credential
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
CODE_GRANT = "authorization_code"
_RENEWAL_GRANT = "refresh_token"
# Where MCP lets a client be sent back to without `https`: the person's own machine.
_OWN_MACHINE = frozenset({"localhost", "127.0.0.1", "::1"})
# An address a client may be sent back to: a host of letters, digits, points and hyphens (or the
# machine's own IPv6 address), a port, and a path and query with nothing that one reader of an
# address takes otherwise than another. No name before the host, no `;`, no wildcard, no fragment.
_WAY_BACK = re.compile(
    r"https?://(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[::1\])(?::[0-9]{1,5})?"
    r"(?:/[A-Za-z0-9/._~%+-]*)?(?:\?[A-Za-z0-9/._~%+=&:-]*)?", re.ASCII | re.IGNORECASE)
# How long Hydra lets an access token live where its client says nothing.
ISSUER_TOKEN_LIFETIME = timedelta(hours=1)
# The longest a token may live from issue to expiry.
MAX_TOKEN_LIFETIME = ISSUER_TOKEN_LIFETIME
# Hydra states a 1 h token as 3601 s from issue to expiry.
_LIFETIME_GRACE = timedelta(minutes=1)
# The only scope an approval grants: it lets a client renew its own token.
GRANTED_SCOPES = frozenset({"offline_access"})

#: The detail of a refusal because what the issuer holds is neither an app's entry nor approvable.
NOT_THE_ENTRY = "client-not-the-entry"

#: Whether a person is a member of any unit now; raises when that cannot be told.
InAUnit = Callable[[str], Awaitable[bool]]

#: The `contract.kind` operations each class of client may be granted at all. A class that is not
#: there may be granted none.
Grantable = Mapping[ClientClass, frozenset[str]]
_NONE_GRANTABLE: Grantable = MappingProxyType({})


async def identify_client_token(
    token: str, *, bindings: BindingStore, issuer: Issuer, audience: str,
    max_lifetime: timedelta = MAX_TOKEN_LIFETIME,
) -> Caller | None:
    """The person an issued token speaks for, asked of the issuer on every request. One no
    person approved here, for another audience or living too long, is nobody; 503 if no answer."""
    outcome, issued = await issuer.introspect(token)
    if outcome.status is OutcomeStatus.DENIED:
        return None
    if outcome.status is not OutcomeStatus.COMPLETE or issued is None:
        raise PersonAuthenticationError("token check unavailable")
    if issued.approval is None or issued.subject == issued.client_id:
        return None  # a client's own token (client credentials) speaks for no person
    if await bindings.client_sign_ins_ended(issued.subject) != issued.approval.ended:
        return None  # ended here since it was approved, whatever the issuer still says
    if audience not in issued.audience:
        return None
    if issued.lifetime > max_lifetime + _LIFETIME_GRACE:
        return None  # a client may change its own lifetimes after a person approved it
    return await person_caller(issued.subject, session_id=None, bindings=bindings,
                               approval=issued.approval)


async def identify_bearer(
    authorization: str | None, *, bindings: BindingStore, sessions: SessionAuthority,
    issuer: Issuer | None, audience: str | None,
    max_lifetime: timedelta = MAX_TOKEN_LIFETIME,
) -> Caller | None:
    """A bearer credential on the public door: an issued token when the door has an issuer,
    otherwise a session token."""
    token = bearer_token(authorization)
    if token is not None and token.startswith(ISSUED_TOKEN_PREFIX):
        if issuer is None or audience is None:
            return None
        return await identify_client_token(
            token, bindings=bindings, issuer=issuer, audience=audience,
            max_lifetime=max_lifetime)
    return await identify_person_token(token, bindings=bindings, sessions=sessions)


async def list_own_client_sign_ins(
    caller: Caller, *, bindings: BindingStore, sessions: SessionAuthority,
    issuer: Issuer | None,
) -> tuple[Outcome, tuple[ClientSignIn, ...] | None]:
    """The client sign-ins the person asking approved. The caller is checked again after the
    read, as for their sessions; without an issuer nothing can be told."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None or issuer is None:
        return unavailable("no-person-or-issuer"), None
    outcome, found = await live_client_sign_ins(
        caller.person_id, bindings=bindings, issuer=issuer)
    if found is None:
        return outcome, None
    if caller.client_sign_in_id is None:
        outcome, _ = await list_own_sessions(caller, bindings=bindings, sessions=sessions)
        return outcome, found if outcome.status is OutcomeStatus.COMPLETE else None
    if all(item.approval.sign_in_id != caller.client_sign_in_id for item in found):
        return unavailable("asking-session-ended"), None
    verdict, _ = await active_canonical_person(bindings, caller.person_id)
    if verdict is not Verdict.ALLOWED:
        return unavailable("caller-changed"), None
    return complete(), found


@dataclass(frozen=True)
class HandOff:
    """Nora's answer to one hand-off: where the browser goes next, what is waiting (which class of
    client, and the operation `kinds` it asks for, `None` for all of the person's), or the fresh
    proof the person must give first."""

    outcome: Outcome
    redirect_to: str | None = None
    asked: ConsentRequest | None = None
    missing: MissingProof | None = None
    client_class: ClientClass | None = None
    kinds: frozenset[str] | None = None


def _person(caller: Caller) -> str | None:
    return caller.person_id if caller.kind is CallerKind.PERSON else None


async def take_code(caller: Caller, *, challenge: str, user_code: str, issuer: Issuer) -> HandOff:
    """Join the signed-in browser to the waiting request whose code the person typed."""
    if _person(caller) is None:
        return HandOff(denied("not-a-person"))
    outcome, target = await issuer.accept_code(challenge=challenge, user_code=user_code)
    return HandOff(outcome, target)


async def answer_login(caller: Caller, *, challenge: str, issuer: Issuer) -> HandOff:
    """Tell the issuer who is signed in: the person the session proves and nobody else."""
    person = _person(caller)
    if person is None:
        return HandOff(denied("not-a-person"))
    outcome, target = await issuer.accept_login(challenge=challenge, subject=person)
    return HandOff(outcome, target)


def return_host(address: str) -> str | None:
    """The host, with its port, of one exact address a client may be sent back to: `https`, or
    `http` on the person's own machine. None for any other, and for one a reader could mistake."""
    if _WAY_BACK.fullmatch(address) is None:
        return None
    try:
        parsed = urlsplit(address)
        host, _ = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return None
    if parsed.scheme != "https" and not (parsed.scheme == "http" and host in _OWN_MACHINE):
        return None
    return parsed.netloc.lower()


def approvable(asked: ConsentRequest, apps: Sequence[App] = ()) -> ClientClass | None:
    """Which class of client a person may approve here, or None: a public one with no token
    lifetimes of its own, none of `apps`, registered for one grant and renewal, and asking by it.
    Its name is its own claim and decides nothing."""
    if (not asked.public or asked.own_lifespans or asked.token_lifetime is not None
            or any(asked.client_id == app.client_id for app in apps)):
        return None
    grants = set(asked.grant_types) - {_RENEWAL_GRANT}
    # A way back is refused in the request itself too: the issuer passes on what a link held.
    if (grants == {DEVICE_GRANT} and asked.begun_by == "device"
            and not asked.redirect_uris and not asked.names_return):
        return ClientClass.COMMAND_LINE
    if (grants == {CODE_GRANT} and asked.begun_by == "code" and asked.response_types == ("code",)
            and asked.proof_key and asked.sent_back_to in asked.redirect_uris
            and all(return_host(address) for address in asked.redirect_uris)):
        return ClientClass.MCP
    return None


def asked_kinds(
    asked: ConsentRequest, client_class: ClientClass, grantable: Grantable,
) -> frozenset[str] | None:
    """The operation kinds a client asks for: its scopes that are named as kinds are, less what its
    class may not be granted. One that names none asks for reads alone, and the command line for
    every kind of the person's, `None`."""
    named = {scope for scope in asked.scopes if "." in scope}
    if client_class is ClientClass.COMMAND_LINE and not named:
        return None
    return frozenset(named) & grantable.get(client_class, frozenset())


def _for_this_nora(asked: ConsentRequest, client_class: ClientClass, audience: str) -> bool:
    """Whether the request names this Nora."""
    # An MCP client does so by RFC 8707's `resource`, often with a slash at its end, which the
    # issuer leaves among what was asked.
    if audience in asked.audience:
        return True
    return client_class is ClientClass.MCP and not asked.audience and [
        named.removesuffix("/") for named in asked.resources] == [audience.removesuffix("/")]


def is_app(asked: ConsentRequest, app: App) -> bool:
    """Whether a request is this entry of the settings and no more, in what the client is and in
    what it asks. A client the issuer was told of differently is not the app it says it is."""
    return (asked.client_id == app.client_id
            and asked.redirect_uris == (app.redirect_url,)
            and asked.sent_back_to == app.redirect_url
            and asked.public and asked.proof_key and asked.pairwise
            and not asked.own_lifespans
            and (asked.token_lifetime or ISSUER_TOKEN_LIFETIME) == app.stay
            and asked.grant_types == ("authorization_code",)
            and asked.response_types == ("code",)
            and asked.scopes == ("openid",) and not asked.audience)


async def _own_request(caller: Caller, challenge: str, issuer: Issuer) -> HandOff:
    outcome, asked = await issuer.consent_request(challenge=challenge)
    if outcome.status is not OutcomeStatus.COMPLETE or asked is None:
        return HandOff(outcome)
    if asked.subject != _person(caller):
        return HandOff(denied("refused"))  # someone else's request reads as an unknown one
    return HandOff(outcome, asked=asked)


async def describe_consent(
    caller: Caller, *, challenge: str, issuer: Issuer, bindings: BindingStore,
    in_a_unit: InAUnit | None = None, apps: Sequence[App] = (), audience: str | None = None,
    grantable: Grantable = _NONE_GRANTABLE,
) -> HandOff:
    """The client sign-in waiting for this person's approval, so the page can name it; or, where
    one of `apps` asks who somebody `in_a_unit` is, that it was told and where the browser goes
    next. Nobody is asked about a client that is not for `audience`, this Nora."""
    found = await _own_request(caller, challenge, issuer)
    if found.asked is None:
        return found
    if any(is_app(found.asked, app) for app in apps):
        person = await bindings.person(found.asked.subject)
        if person is None:
            return HandOff(unavailable("no-identity-record"))
        if in_a_unit is None:
            return HandOff(unavailable("memberships-unread"))
        if not await in_a_unit(person.person_id):
            return HandOff(denied("no-membership"))
        return HandOff(*await issuer.accept_app(
            challenge=challenge, name=person.display_name.strip()))
    client_class = approvable(found.asked, apps)
    if (client_class is None or audience is None
            or not _for_this_nora(found.asked, client_class, audience)):
        return HandOff(denied(NOT_THE_ENTRY))
    return replace(found, client_class=client_class,
                   kinds=asked_kinds(found.asked, client_class, grantable))


def _approved(person: str, client_id: str, outcome: Outcome) -> None:
    """Enter in the audit log that `person` approved a client, by the issuer's id for it."""
    if outcome.status is OutcomeStatus.DENIED:
        return
    known: UUID | None = parse_uuid(client_id)
    # An issuer that did not answer may have recorded it.
    done = outcome.status is OutcomeStatus.COMPLETE
    happened(CLIENT_APPROVED, actor="person", person=person, object_id=known,
             target=client_id if known is None else None,
             status="success" if done else "unknown", reason=None if done else "unconfirmed")


#: How each end of an operation is entered, with the reason of one that did not succeed.
_ENDED: Mapping[OperationOutcome, tuple[Status, str | None]] = MappingProxyType({
    OperationOutcome.COMPLETE: ("success", None),
    OperationOutcome.PENDING: ("success", None),
    OperationOutcome.DENIED: ("failure", "denied"),
    OperationOutcome.REJECTED: ("failure", "refused"),
    OperationOutcome.UNSUPPORTED: ("failure", "refused"),
    OperationOutcome.INCOMPLETE: ("unknown", "unfinished"),
    OperationOutcome.UNCERTAIN: ("unknown", "unconfirmed"),
    OperationOutcome.UNAVAILABLE: ("failure", "unavailable"),
})


def client_used(caller: Caller, kind: str, outcome: OperationOutcome) -> None:
    """Enter in the audit log what an MCP client did for the person who allowed it, and through
    which client sign-in, so that one somebody was tricked into leaves a trace of its use."""
    status, reason = _ENDED[outcome]
    happened(CLIENT_USED, actor="person", person=caller.person_id, target=kind, status=status,
             reason=reason, through=caller.client_sign_in_id)


async def decide_consent(
    caller: Caller, *, challenge: str, client_id: str, approve: bool, issuer: Issuer,
    audience: str, missing_step: Callable[[Caller], Awaitable[MissingProof | None]],
    bindings: BindingStore, kinds: frozenset[str] | None = None, apps: Sequence[App] = (),
    grantable: Grantable = _NONE_GRANTABLE,
) -> HandOff:
    """Approve or refuse the waiting client sign-in the person was shown. Approving needs fresh
    proof on the very session asking and grants only this Nora, for the `kinds` the person names of
    those its class may have or, with `None`, those the client asked for."""
    found = await _own_request(caller, challenge, issuer)
    if found.asked is None:
        return found
    if found.asked.client_id != client_id:
        return HandOff(denied("refused"))
    if not approve:
        outcome, target = await issuer.refuse_consent(challenge=challenge)
        return HandOff(outcome, target)
    client_class = approvable(found.asked, apps)
    if (caller.session_id is None or client_class is None
            or not _for_this_nora(found.asked, client_class, audience)):
        return HandOff(denied("refused"))
    if kinds is None:
        kinds = asked_kinds(found.asked, client_class, grantable)
    elif not kinds <= grantable.get(client_class, frozenset()):
        return HandOff(denied("kind-not-grantable"))
    # Read before the proof is asked for, so an ending at any moment from here on outdates it.
    ended = await bindings.client_sign_ins_ended(found.asked.subject)
    if ended is None:
        return HandOff(denied("refused"))
    # Raises when it cannot be checked, and nothing is approved. Its read also requires the
    # caller's own session to be live still.
    if (missing := await missing_step(caller)) is not None:
        return HandOff(denied("fresh-proof-required"), missing=missing)
    if audience not in found.asked.registered_for:
        # An MCP client registers itself and knows no audience, and the issuer renews a token only
        # for one its client is registered for.
        registered = await issuer.register_for(
            client_id=client_id, audience=(*found.asked.registered_for, audience))
        if registered.status is not OutcomeStatus.COMPLETE:
            return HandOff(registered)
    outcome, target = await issuer.accept_consent(
        challenge=challenge, scopes=tuple(sorted(GRANTED_SCOPES & set(found.asked.scopes))),
        audience=(audience,), approved_with=caller.session_id,
        approval=Approval(
            found.asked.request_id, found.asked.client_name, ended, client_class, kinds),
    )
    _approved(found.asked.subject, client_id, outcome)
    return HandOff(outcome, target)
