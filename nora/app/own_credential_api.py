"""The private door's `system` `own-credentials`: what one of Nora's own services, such as a
bridge, is handed to connect with (docs/design/system/connections.md). Each is told of the one
connection it is registered for, and of no other."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.credentials import CredentialActor, CredentialError, NoCredentialError
from nora.infra.sql.connections import ConnectionDesk
from nora.infra.sql.credentials import CredentialCustody
from nora.obs.logging import never_log
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.app.own_credential_api")

_SOURCE = "system.own_credentials"
#: What a service that was given its credential at the host says it holds.
AT_HOST = "host"


class OwnCredentialQuery(BaseModel):
    """What it holds now, so that a value is handed over once and not at each asking."""

    model_config = ConfigDict(extra="forbid")

    version: str | None = Field(
        default=None, max_length=128,
        description="The version it runs with, or `host` where it was given one there.")


class OwnCredentialItem(BaseModel):
    """What the asking service connects with."""

    id: str = Field(description="The connection.")
    state: Literal["waiting", "paused", "given"]
    version: str | None = None
    value: str | None = Field(
        default=None, repr=False, description="Null while it holds this version already.")


class OwnCredentials:
    """Hands each service its own, and keeps who said that the host gave it one. `taken` is told
    when a new one was handed over."""

    def __init__(self, custody: CredentialCustody, desk: ConnectionDesk) -> None:
        self._custody, self._desk = custody, desk
        #: By connection: whether its process runs with the host's.
        self.at_host: dict[str, bool] = {}
        self.taken: Callable[[str], Awaitable[None]] | None = None
        #: By connection: the version that does not open, which is not tried again.
        self._broken: dict[str, str] = {}

    async def hand(
        self, connection: str, held: str | None, *, process: str,
    ) -> OwnCredentialItem | None:
        """Its own, or None where there is one that does not open."""
        self.at_host[connection] = held == AT_HOST
        now = (await self._desk.in_use()).get(connection)
        if now is None or held == AT_HOST:
            return OwnCredentialItem(id=connection, state="waiting")
        if now.paused:
            return OwnCredentialItem(id=connection, state="paused")
        if now.version == held:
            return OwnCredentialItem(id=connection, state="given", version=held)
        if self._broken.get(connection) == now.version:
            return None
        try:
            opened = await self._custody.open_credential(
                connection, now.name, by=CredentialActor(process=process))
        except NoCredentialError:  # removed at this moment
            return OwnCredentialItem(id=connection, state="waiting")
        except CredentialError as exc:
            log.error("the credential of %s does not open (%s)", connection, type(exc).__name__)
            self._broken[connection] = now.version
            return None
        never_log(opened.value.reveal())
        if self.taken is not None:
            await self.taken(connection)
        return OwnCredentialItem(id=connection, state="given", version=opened.version,
                                 value=opened.value.reveal())


def own_credentials_route(
    credentials: OwnCredentials | None,
) -> CollectionRoute[OwnCredentialItem]:
    """Declare it for services alone. One that is registered for no connection finds nothing, and
    so does each while no credential is taken here."""

    async def _list(request: ReadRequest) -> Read[Page[OwnCredentialItem]]:
        now, scope = datetime.now(UTC), Scope(kind=ScopeKind.SELF)
        service, query = request.caller.service, request.params
        if credentials is None or service is None or service.connection is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=now,
                        source=_SOURCE, scope=scope)
        held = query.version if isinstance(query, OwnCredentialQuery) else None
        item = await credentials.hand(service.connection, held, process=service.name)
        if item is None:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=_SOURCE, scope=scope, failed_sources=(_SOURCE,), complete=False)
        return Read(outcome=ReadOutcome.OK, payload=Page(items=(item,), order="id"),
                    observed_at=now, source=_SOURCE, scope=scope)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="own-credentials", stable_name="own_credentials",
        summary="Hand a service of Nora's the credential it connects with.",
        item_type=OwnCredentialItem, callers=frozenset({CallerKind.SERVICE}), list_handler=_list,
        query_type=OwnCredentialQuery,
        description="For a service that is registered for one connection: whether there is a "
        "credential, whether it is paused, and its value where the service does not hold that "
        "version yet. It is asked for at the start and again while the service runs.")
