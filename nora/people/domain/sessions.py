"""Session-authority, session-opener, issuer and sign-in-code ports for signed-in API callers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from nora.domain.authentication import ConsentRequest, IssuedToken, OpenedSession, PersonSession
from nora.domain.managed import Outcome
from nora.domain.otp_account import VerifiedAccountCode


@dataclass(frozen=True)
class StrongProofs:
    """The kinds of strong proof one identity has set up: `passkey`, `second_factor`, or the
    authority's own name for one no step here takes. An inactive identity signs nobody in."""

    kinds: frozenset[str] = frozenset()
    active: bool = True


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
    ) -> tuple[Outcome, StrongProofs | None]:
        """What the identity with `external_id` has set up. One nobody holds is denied."""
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

    async def accept_consent(
        self, *, challenge: str, scopes: tuple[str, ...], audience: tuple[str, ...],
        approved_with: str,
    ) -> tuple[Outcome, str | None]:
        """Approve `scopes` for `audience`, recording the approving session and marking
        every token of the approval."""
        ...

    async def refuse_consent(self, *, challenge: str) -> tuple[Outcome, str | None]:
        """Refuse it."""
        ...


@runtime_checkable
class SessionOpener(Protocol):
    """Opens a session for one canonical person and ends a session by its token."""

    async def open_session(
        self, *, external_id: str
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a live session for the active identity with `external_id`."""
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
