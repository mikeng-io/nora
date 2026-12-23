"""Kratos adapters implementing `SessionAuthority` and `SessionOpener`."""

from __future__ import annotations

from nora.domain.authentication import OpenedSession, PersonSession, StrongProofs
from nora.domain.managed import Outcome, OutcomeStatus, complete, denied, unavailable
from nora.infra.ory import KratosClient, KratosPublicClient, KratosSession
from nora.people.domain.sessions import SessionAuthority, SessionOpener, SessionsEnded

#: Kratos's names for the kinds of strong proof Nora has a step for.
_PROOF_KINDS = {"passkey": "passkey", "totp": "second_factor"}


def _to_person_session(session: KratosSession) -> PersonSession:
    return PersonSession(
        session_id=session.session_id,
        external_id=session.identity.external_id,
        authenticated_at=session.authenticated_at,
        expires_at=session.expires_at,
        methods=session.methods,
        active=session.active,
        proofs=session.proofs,
    )


class KratosSessionAuthority(SessionAuthority):
    """Validates session tokens via Kratos public and lists sessions via Kratos admin."""

    def __init__(
        self,
        *,
        public: KratosPublicClient,
        admin: KratosClient,
        sessions_ended: SessionsEnded | None = None,
    ) -> None:
        self._public = public
        self._admin = admin
        self._sessions_ended = sessions_ended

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

    async def end_session(self, *, external_id: str, session_id: str) -> Outcome:
        id_outcome, identity = await self._admin.get_by_external_id(external_id)
        if id_outcome.status is not OutcomeStatus.COMPLETE or identity is None:
            return id_outcome
        ended = await self._admin.drop_session(
            kratos_identity_id=identity.kratos_identity_id, session_id=session_id,
        )
        if ended.status is OutcomeStatus.COMPLETE and self._sessions_ended is not None:
            await self._sessions_ended(external_id, session_id)
        return ended

    async def strong_proofs(
        self, *, external_id: str,
    ) -> tuple[Outcome, StrongProofs | None]:
        outcome, identity = await self._admin.get_by_external_id(external_id)
        if outcome.status is not OutcomeStatus.COMPLETE or identity is None:
            return outcome, None
        return complete(), StrongProofs(
            frozenset(_PROOF_KINDS.get(kind, kind) for kind in identity.strong),
            active=identity.state == "active")


class KratosSessionOpener(SessionOpener):
    """Opens a session for one active identity via Kratos admin recovery code and ends
    sessions by token via Kratos public logout."""

    def __init__(
        self,
        *,
        public: KratosPublicClient,
        admin: KratosClient,
    ) -> None:
        self._public = public
        self._admin = admin

    async def open_session(
        self, *, external_id: str
    ) -> tuple[Outcome, OpenedSession | None]:
        if not external_id or not external_id.strip():
            return denied("invalid-external-id"), None
        id_outcome, identity = await self._admin.get_by_external_id(external_id)
        if id_outcome.status is not OutcomeStatus.COMPLETE or identity is None:
            return id_outcome, None
        if identity.state != "active":
            return denied("inactive"), None
        code_outcome, recovery = await self._admin.create_recovery_code(
            kratos_identity_id=identity.kratos_identity_id,
        )
        if code_outcome.status is not OutcomeStatus.COMPLETE or recovery is None:
            return code_outcome, None
        redeem_outcome, token = await self._public.complete_recovery_code(
            flow_id=recovery.flow_id,
            code=recovery.code,
        )
        if redeem_outcome.status is not OutcomeStatus.COMPLETE or token is None:
            return redeem_outcome, None
        opened: OpenedSession | None = None
        try:
            who_outcome, session = await self._public.whoami(token)
            if who_outcome.status is not OutcomeStatus.COMPLETE or session is None:
                return who_outcome, None
            if session.identity.external_id != external_id:
                return unavailable("session-owner-mismatch"), None
            opened = OpenedSession(token=token, session=_to_person_session(session))
            return complete(), opened
        finally:
            if opened is None:  # a cancelled request included
                await self._public.logout(token)

    async def end_session(self, session_token: str) -> Outcome:
        return await self._public.logout(session_token)
