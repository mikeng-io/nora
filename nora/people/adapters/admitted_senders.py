"""Read the managed grants for a bridge's access list: Keto's read listener and a database role
that may look at the account bindings. It holds no address that writes either."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import aiohttp

from nora.domain.admitted_senders import AdmittedSenders, SendersUnreadableError
from nora.infra.ory import KetoClient, OrySession
from nora.infra.sql.identity_views import stored_ids_on
from nora.infra.sql.managed_claims import first_account_door
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.people.app.admitted_senders import admitted_senders
from nora.people.app.managed_authority import AuthorityService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config.identity import ManagedOryConfig
    from nora.policy import Policy

log = logging.getLogger("nora.people.admitted_senders")

OpenSession = Callable[["ManagedOryConfig", aiohttp.ClientSession], Awaitable[OrySession]]


class ManagedSenders:
    """One reader for every platform a process publishes; it connects at the first question."""

    def __init__(
        self, engine: AsyncEngine, credentials: Mapping[str, str], open_session: OpenSession,
    ) -> None:
        self._engine, self._credentials = engine, credentials
        self._open_session = open_session
        self._http: aiohttp.ClientSession | None = None
        self._grants: KetoGrantStore | None = None
        self._opening = asyncio.Lock()
        self._door_unread = False

    async def _store(self, managed: ManagedOryConfig) -> KetoGrantStore:
        async with self._opening:
            if self._grants is None:
                key = self._credentials.get(managed.keto_key_env) if managed.keto_key_env else None
                if managed.keto_key_env and not key:
                    raise SendersUnreadableError("keto-key-missing")
                if self._http is None:
                    self._http = aiohttp.ClientSession()
                self._grants = KetoGrantStore(KetoClient(
                    session=await self._open_session(managed, self._http),
                    read_url=managed.keto_read_url, write_url="",
                    timeout_seconds=managed.timeout_seconds, api_key=key))
            return self._grants

    async def read(
        self, managed: ManagedOryConfig, policy: Policy, platform: str,
    ) -> AdmittedSenders:
        authority = AuthorityService(
            SqlBindingStore(self._engine), SqlStatementRecord(self._engine),
            await self._store(managed), FileTopologySource(policy))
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
        if self._http is not None:
            await self._http.close()
        await self._engine.dispose()
