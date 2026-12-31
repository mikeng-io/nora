"""Session-authority, session-opener, issuer and sign-in-code ports for signed-in API callers."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

from nora.domain.authentication import (
    Approval,
    ClientSignIn,
    ConsentRequest,
    IssuedToken,
    OpenedSession,
    PersonSession,
)
from nora.domain.managed import Outcome
from nora.domain.otp_account import VerifiedAccountCode

#: Told of a person whose sessions Nora has ended: the one session, or None for all of them.
SessionsEnded = Callable[[str, str | None], Awaitable[None]]
#: The journal kind that owes the issuer the clearing of what was ended here.
CLEAR_CLIENT_SIGN_INS = "clear_client_sign_ins"
#: Set on one that a membership's end owes: it concerns apps alone, and only whoever is in no unit.
LEFT = "left"


@runtime_checkable
class SessionAuthority(Protocol):
    """Validates presented session tokens and lists one person's active sessions."""

    async def whoami(
        self, session_token: str
    ) -> tuple[Outcome, PersonSession | None]:
        """Resolve a session token to its active session, or denied / unavailable."""
        ...

    async def list_sessions(
        self, *, external_id: str
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        """List active sessions held by the person identified by `external_id`."""
        ...

    async def end_session(self, *, external_id: str, session_id: str) -> Outcome:
        """End `session_id`, which the caller has found among `external_id`'s sessions. It
        does not check ownership: Kratos ends a session by id whoever holds it."""
        ...

    async def strong_proofs(
        self, *, external_id: str,
    ) -> tuple[Outcome, frozenset[str] | None]:
        """The kinds of strong proof the identity with `external_id` has set up: `passkey`,
        `second_factor`, or the service's own name for one no step here takes. One nobody holds
        is denied."""
        ...


@runtime_checkable
class Issuer(Protocol):
    """The issuer of client sign-ins (Ory Hydra). It knows no person: Nora answers its
    hand-offs, each named by a challenge, and asks it about every token presented."""

    async def introspect(self, token: str) -> tuple[Outcome, IssuedToken | None]:
        """What a presented access token is, or denied when it is not a live one."""
        ...

    async def accept_code(self, *, challenge: str, user_code: str) -> tuple[Outcome, str | None]:
        """Join the browser to the waiting request whose code was typed; where it goes next."""
        ...

    async def accept_login(self, *, challenge: str, subject: str) -> tuple[Outcome, str | None]:
        """Tell the issuer which person is signed in; where the browser goes next."""
        ...

    async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest | None]:
        """The client sign-in waiting for approval."""
        ...

    async def register_for(self, *, client_id: str, audience: tuple[str, ...]) -> Outcome:
        """Register the client for `audience`, all of it, so that its tokens can be renewed."""
        ...

    async def accept_consent(
        self, *, challenge: str, scopes: tuple[str, ...], audience: tuple[str, ...],
        approved_with: str, approval: Approval,
    ) -> tuple[Outcome, str | None]:
        """Approve `scopes` for `audience`, recording the approving session and marking
        every token with `approval`."""
        ...

    async def accept_app(self, *, challenge: str, name: str) -> tuple[Outcome, str | None]:
        """Tell an app who the person is, by the number made for it and `name`, and no more."""
        ...

    async def refuse_consent(self, *, challenge: str) -> tuple[Outcome, str | None]:
        """Refuse it."""
        ...

    async def client_sign_ins(
        self, *, subject: str,
    ) -> tuple[Outcome, tuple[ClientSignIn, ...] | None]:
        """Every client sign-in `subject` approved and has not ended, and nobody else's."""
        ...

    async def end_client_sign_in(self, *, sign_in_id: str) -> Outcome:
        """End `sign_in_id`, which the caller has found among the person's own: the issuer does
        not check whose it is."""
        ...

    async def end_app(self, *, subject: str, client_id: str) -> Outcome:
        """End every yes that `subject` was given for the app `client_id`, and its tokens."""
        ...


@runtime_checkable
class SessionOpener(Protocol):
    """Opens a session for one canonical person and ends a session by its token."""

    async def open_session(
        self, *, external_id: str
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a live session for the identity with `external_id`; the caller says who may."""
        ...

    async def end_session(self, session_token: str) -> Outcome:
        """End the session identified by `session_token`."""
        ...


@runtime_checkable
class SignInCodes(Protocol):
    """Managed one-time sign-in codes: a recorded request, sent where the account is held, and
    account-bound redemption."""

    @property
    def managed(self) -> bool:
        """True only when backed by managed identity authorities (never file identity)."""
        ...

    async def record_request(
        self,
        *,
        challenge_id: uuid.UUID,
        identifier: str,
        platform: str,
        purpose: str,
    ) -> None:
        """Resolve, rate-limit and record a request for `challenge_id`; its code is made and sent
        by the process that holds the account's platform."""
        ...

    async def verify_account(
        self,
        *,
        challenge_id: str,
        code: str,
        purpose: str,
    ) -> VerifiedAccountCode | None:
        """Verify one code and revalidate the bound account."""
        ...
