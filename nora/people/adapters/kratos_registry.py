"""Resolve concurrent external_id conflicts by reading the existing Kratos identity. The collision
proves existence only and cannot establish that two people are one."""

from __future__ import annotations

from nora.domain.managed import Outcome, OutcomeStatus, complete
from nora.domain.managed_ports import IdentityRegistry
from nora.infra.ory import KratosClient
from nora.people.domain.sessions import SessionsEnded


class KratosIdentityRegistry(IdentityRegistry):
    def __init__(
        self, client: KratosClient, *, sessions_ended: SessionsEnded | None = None,
    ) -> None:
        self._client = client
        self._sessions_ended = sessions_ended

    async def ensure_identity(
        self, *, external_id: str,
    ) -> tuple[Outcome, str | None]:
        outcome, identity = await self._client.create_identity(external_id=external_id)
        if identity is not None:
            return outcome, identity.kratos_identity_id
        if outcome.detail != "external-id-conflict":
            return outcome, None
        # 409: an identity already holds this external_id. Read it back —
        # re-running a half-completed registration lands here and must
        # recover the SAME identity the first attempt created.
        outcome2, existing = await self._client.get_by_external_id(external_id)
        if existing is not None:
            return complete("read-back"), existing.kratos_identity_id
        return outcome2, None

    async def reachable(self) -> bool:
        outcome, _ = await self._client.get_by_external_id("readiness-probe")
        return outcome.status is not OutcomeStatus.UNAVAILABLE

    async def let_in_again(self, *, external_id: str) -> Outcome:
        outcome, identity = await self._client.get_by_external_id(external_id)
        if identity is None:
            return complete() if outcome.status is OutcomeStatus.DENIED else outcome
        ended = await self.drop_sessions(external_id=external_id)
        if ended.status is not OutcomeStatus.COMPLETE or identity.state == "active":
            return ended
        return await self._client.activate(kratos_identity_id=identity.kratos_identity_id)

    async def drop_sessions(self, *, external_id: str) -> Outcome:
        outcome, identity = await self._client.get_by_external_id(external_id)
        if identity is None:
            return outcome
        ended = await self._client.drop_sessions(kratos_identity_id=identity.kratos_identity_id)
        if ended.status is OutcomeStatus.COMPLETE and self._sessions_ended is not None:
            await self._sessions_ended(external_id, None)
        return ended

    async def aclose(self) -> None:
        """The client shares the caller's session — nothing to close."""
