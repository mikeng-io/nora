"""Session-authority, session-opener and sign-in-code ports for signed-in API callers."""

from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from nora.domain.authentication import OpenedSession, PersonSession
from nora.domain.managed import Outcome
from nora.domain.otp_account import VerifiedAccountCode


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

    async def second_factor(self, *, external_id: str) -> tuple[Outcome, bool | None]:
        """Whether the person identified by `external_id` has set up a second factor or a
        passkey; an identity nobody holds is denied."""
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
    """Managed one-time sign-in codes: background delivery and account-bound redemption."""

    @property
    def managed(self) -> bool:
        """True only when backed by managed identity authorities (never file identity)."""
        ...

    async def deliver_request(
        self,
        *,
        challenge_id: uuid.UUID,
        identifier: str,
        platform: str,
        purpose: str,
    ) -> None:
        """Resolve, rate-limit, record and send one code for `challenge_id`."""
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
