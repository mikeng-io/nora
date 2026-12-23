"""In-memory `SessionAuthority`, held to the same contract suite as the Kratos adapter."""

from __future__ import annotations

from dataclasses import replace

from nora.domain.authentication import PersonSession
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.people.domain.sessions import StrongProofs


class FakeSessionAuthority:
    """Sessions by token and by holder. An identity nobody admitted is absent, not empty."""

    def __init__(self) -> None:
        self.by_token: dict[str, PersonSession] = {}
        self.admitted: set[str] = set()
        self.suspended: set[str] = set()
        self.strong: dict[str, frozenset[str]] = {}
        self.down = False

    def mint(self, token: str, session: PersonSession) -> None:
        self.by_token[token] = session
        if session.external_id is not None:
            self.admitted.add(session.external_id)

    def end(self, session_id: str) -> None:
        for token, session in self.by_token.items():
            if session.session_id == session_id:
                self.by_token[token] = replace(session, active=False)

    async def whoami(self, session_token: str) -> tuple[Outcome, PersonSession | None]:
        if self.down:
            return unavailable("down"), None
        session = self.by_token.get(session_token)
        if session is None or not session.active or session.external_id in self.suspended:
            return denied("unauthenticated"), None
        return complete(), session

    async def list_sessions(
        self, *, external_id: str,
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        if self.down:
            return unavailable("down"), None
        if external_id not in self.admitted:
            return denied("absent"), None
        return complete(), tuple(
            s for s in self.by_token.values() if s.external_id == external_id and s.active
        )

    async def end_session(self, *, external_id: str, session_id: str) -> Outcome:
        if self.down:
            return unavailable("down")
        if external_id not in self.admitted:
            return denied("absent")
        self.end(session_id)
        return complete()

    async def strong_proofs(
        self, *, external_id: str,
    ) -> tuple[Outcome, StrongProofs | None]:
        if self.down:
            return unavailable("down"), None
        if external_id not in self.admitted:
            return denied("absent"), None
        return complete(), StrongProofs(
            self.strong.get(external_id, frozenset()), active=external_id not in self.suspended)
