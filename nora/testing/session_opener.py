"""In-memory `SessionOpener`, held to the same contract suite as the Kratos adapter."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from nora.domain.authentication import OpenedSession, PersonSession
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.testing.session_authority import FakeSessionAuthority


def _now_utc() -> datetime:
    return datetime.now(UTC)


class FakeSessionOpener:
    """Opens and ends sessions against a shared `FakeSessionAuthority`."""

    def __init__(
        self,
        authority: FakeSessionAuthority | None = None,
        *,
        clock: Callable[[], datetime] = _now_utc,
        lifespan: timedelta = timedelta(hours=720),
    ) -> None:
        self.authority = authority if authority is not None else FakeSessionAuthority()
        self._clock = clock
        self._lifespan = lifespan
        self.down = False

    async def open_session(
        self, *, external_id: str
    ) -> tuple[Outcome, OpenedSession | None]:
        if self.down or self.authority.down:
            return unavailable("down"), None
        if not external_id or not external_id.strip():
            return denied("invalid-external-id"), None
        if external_id not in self.authority.admitted:
            return denied("absent"), None
        if external_id in self.authority.suspended:
            return denied("inactive"), None
        now = self._clock()
        token = f"ory_st_{uuid.uuid4().hex}"
        session = PersonSession(
            session_id=str(uuid.uuid4()),
            external_id=external_id,
            authenticated_at=now,
            expires_at=now + self._lifespan,
            methods=("code_recovery",),
            active=True,
        )
        self.authority.mint(token, session)
        return complete(), OpenedSession(token=token, session=session)

    async def end_session(self, session_token: str) -> Outcome:
        if self.down or self.authority.down:
            return unavailable("down")
        if not session_token or not session_token.strip() or any(
            ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in session_token
        ):
            return denied("invalid-token")
        session = self.authority.by_token.get(session_token)
        if session is None:
            return denied("unauthenticated")
        self.authority.end(session.session_id)
        return complete()
