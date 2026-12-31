"""Read for a bridge's access list whom Nora's record admits, over a database role that may only
look at people, their accounts and the statements."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from nora.domain.admitted_senders import AdmittedSenders
from nora.infra.sql.identity_views import stored_ids_on
from nora.infra.sql.managed_claims import first_account_door
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.record_grant_store import RecordGrantStore
from nora.people.app.admitted_senders import admitted_senders
from nora.people.app.managed_authority import AuthorityService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.policy import Policy

log = logging.getLogger("nora.people.admitted_senders")


class ManagedSenders:
    """One reader for every platform a process publishes; it connects at the first question."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._door_unread = False

    async def read(self, policy: Policy, platform: str) -> AdmittedSenders:
        authority = AuthorityService(
            SqlBindingStore(self._engine), SqlStatementRecord(self._engine),
            RecordGrantStore(self._engine), FileTopologySource(policy))
        admitted = await admitted_senders(
            authority, policy, platform, await stored_ids_on(self._engine, platform))
        try:
            until, unlink = await first_account_door(self._engine, platform)
        except Exception as error:  # noqa: BLE001 — nobody new is let in, and all others stay
            if not self._door_unread:
                log.error("who waits for a first account cannot be read: %s", type(error).__name__)
            self._door_unread = True
            return admitted
        self._door_unread = False
        if until is not None and until <= datetime.now(UTC):
            until = None
        return replace(admitted, link_until=until, unlink=unlink)

    async def close(self) -> None:
        await self._engine.dispose()
