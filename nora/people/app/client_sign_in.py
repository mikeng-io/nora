"""Client sign-ins and apps: the door's check of an issued token, and Nora's answers to the issuer.

Hydra knows no person: it asks who is signed in and for consent, and Nora answers from the browser's
session (docs/design/api/callers.md, «Client sign-in», «Apps»).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from nora.domain.api import Caller, CallerKind, MissingProof
from nora.domain.authentication import App, Approval, ClientSignIn, ConsentRequest
from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import (
    PersonAuthenticationError,
    active_canonical_person,
    bearer_token,
    identify_person_token,
    list_own_sessions,
    live_client_sign_ins,
    person_caller,
)
from nora.people.domain.sessions import Issuer, SessionAuthority

# Hydra prefixes its access tokens; a Kratos session token never carries this prefix.
ISSUED_TOKEN_PREFIX = "ory_at_"  # noqa: S105 — a prefix, not a credential
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# How long Hydra lets an access token live where its client says nothing.
ISSUER_TOKEN_LIFETIME = timedelta(hours=1)
# The longest a token may live from issue to expiry.
MAX_TOKEN_LIFETIME = ISSUER_TOKEN_LIFETIME
# Hydra states a 1 h token as 3601 s from issue to expiry.
_LIFETIME_GRACE = timedelta(minutes=1)
# The only scope an approval grants: it lets the command line renew its own token.
GRANTED_SCOPES = frozenset({"offline_access"})

#: The detail of a refusal because what the issuer holds is neither an app's entry nor approvable.
NOT_THE_ENTRY = "client-not-the-entry"

#: Whether a person is a member of any unit now; raises when that cannot be told.
InAUnit = Callable[[str], Awaitable[bool]]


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
    """Nora's answer to one hand-off: where the browser goes next, what is waiting, or the
    fresh proof the person must give first."""

    outcome: Outcome
    redirect_to: str | None = None
    asked: ConsentRequest | None = None
    missing: MissingProof | None = None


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


def approvable(asked: ConsentRequest) -> bool:
    """Only the command line is approvable: a public device-grant client with no redirect and
    no token lifetimes of its own. Its name is its own claim and decides nothing."""
    return (asked.public and not asked.redirect_uris and not asked.own_lifespans
            and asked.token_lifetime is None and DEVICE_GRANT in asked.grant_types
            and set(asked.grant_types) <= {DEVICE_GRANT, "refresh_token"})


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
    in_a_unit: InAUnit | None = None, apps: Sequence[App] = (),
) -> HandOff:
    """The client sign-in waiting for this person's approval, so the page can name it; or, where
    one of `apps` asks who they are, that it was told and where the browser goes next. An app is
    told only of somebody `in_a_unit`, which raises when it cannot be told."""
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
    if not approvable(found.asked):
        return HandOff(denied(NOT_THE_ENTRY))
    return found


async def decide_consent(
    caller: Caller, *, challenge: str, client_id: str, approve: bool, issuer: Issuer,
    audience: str, missing_step: Callable[[Caller], Awaitable[MissingProof | None]],
    bindings: BindingStore, kinds: frozenset[str] | None = None,
) -> HandOff:
    """Approve or refuse the waiting client sign-in the person was shown. Approving needs
    fresh proof on the very session asking, names the client and grants only this Nora, for
    the operation `kinds` named or, with `None`, every one of the person's."""
    found = await _own_request(caller, challenge, issuer)
    if found.asked is None:
        return found
    if found.asked.client_id != client_id:
        return HandOff(denied("refused"))
    if not approve:
        outcome, target = await issuer.refuse_consent(challenge=challenge)
        return HandOff(outcome, target)
    if caller.session_id is None or audience not in found.asked.audience \
            or not approvable(found.asked):
        return HandOff(denied("refused"))
    # Read before the proof is asked for, so an ending at any moment from here on outdates it.
    ended = await bindings.client_sign_ins_ended(found.asked.subject)
    if ended is None:
        return HandOff(denied("refused"))
    # Raises when it cannot be checked, and nothing is approved. Its read also requires the
    # caller's own session to be live still.
    if (missing := await missing_step(caller)) is not None:
        return HandOff(denied("fresh-proof-required"), missing=missing)
    outcome, target = await issuer.accept_consent(
        challenge=challenge, scopes=tuple(sorted(GRANTED_SCOPES & set(found.asked.scopes))),
        audience=(audience,), approved_with=caller.session_id,
        approval=Approval(found.asked.request_id, found.asked.client_name, ended, kinds),
    )
    return HandOff(outcome, target)
