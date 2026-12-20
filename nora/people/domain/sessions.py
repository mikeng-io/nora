"""Domain session value and session-authority port for signed-in API callers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from nora.domain.managed import Outcome


@dataclass(frozen=True)
class PersonSession:
    """One session held by an identity, without device details, addresses or tokens."""

    session_id: str
    external_id: str | None
    authenticated_at: datetime
    expires_at: datetime
    methods: tuple[str, ...]
    active: bool = True

    def __post_init__(self) -> None:
        if not self.session_id.strip():
            raise ValueError("PersonSession.session_id must be non-empty")
        if self.authenticated_at.tzinfo is None or self.authenticated_at.utcoffset() is None:
            raise ValueError("PersonSession.authenticated_at must be timezone-aware")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise ValueError("PersonSession.expires_at must be timezone-aware")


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
