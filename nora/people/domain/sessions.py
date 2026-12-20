"""Session-authority port for signed-in API callers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from nora.domain.authentication import PersonSession
from nora.domain.managed import Outcome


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
