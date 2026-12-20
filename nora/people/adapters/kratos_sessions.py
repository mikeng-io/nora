"""Kratos adapter implementing `SessionAuthority` over public and admin listeners."""

from __future__ import annotations

from nora.domain.authentication import PersonSession
from nora.domain.managed import Outcome, OutcomeStatus, complete, unavailable
from nora.infra.ory import KratosClient, KratosPublicClient, KratosSession
from nora.people.domain.sessions import SessionAuthority


def _to_person_session(session: KratosSession) -> PersonSession:
    return PersonSession(
        session_id=session.session_id,
        external_id=session.identity.external_id,
        authenticated_at=session.authenticated_at,
        expires_at=session.expires_at,
        methods=session.methods,
        active=session.active,
    )


class KratosSessionAuthority(SessionAuthority):
    """Validates session tokens via Kratos public and lists sessions via Kratos admin."""

    def __init__(
        self,
        *,
        public: KratosPublicClient,
        admin: KratosClient,
    ) -> None:
        self._public = public
        self._admin = admin

    async def whoami(
        self, session_token: str
    ) -> tuple[Outcome, PersonSession | None]:
        outcome, session = await self._public.whoami(session_token)
        if outcome.status is not OutcomeStatus.COMPLETE or session is None:
            return outcome, None
        return complete(), _to_person_session(session)

    async def list_sessions(
        self, *, external_id: str
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        id_outcome, identity = await self._admin.get_by_external_id(external_id)
        if id_outcome.status is not OutcomeStatus.COMPLETE or identity is None:
            return id_outcome, None
        list_outcome, sessions = await self._admin.list_sessions(
            kratos_identity_id=identity.kratos_identity_id,
            active=True,
        )
        if list_outcome.status is not OutcomeStatus.COMPLETE or sessions is None:
            return list_outcome, None
        if any(item.identity.external_id != external_id for item in sessions):
            return unavailable("session-owner-mismatch"), None
        return complete(), tuple(_to_person_session(item) for item in sessions)
