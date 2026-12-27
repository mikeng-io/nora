"""The main process's part of the connections (docs/design/system/connections.md): it says which
of them stand at the host, and carries out what the public door recorded."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from nora.app.connection_trials import Trial, Tried, trials
from nora.app.given_keys import OutsideCustody
from nora.app.known_services import known_services
from nora.domain.connections import (
    ACCEPT,
    END,
    GIVE,
    LEAVE,
    PAUSE,
    ConnectionRefusal,
    KnownService,
)
from nora.domain.credentials import CredentialActor, CredentialError, NoCredentialError
from nora.infra.sql.connections import Attempt, ConnectionDesk
from nora.infra.sql.credentials import CredentialCustody
from nora.obs.logging import never_log

log = logging.getLogger("nora.app.connecting")

#: How often the host's credentials are looked at, and what somebody asked where that can be done,
#: in seconds.
_HOST_SECONDS, _ASKED_SECONDS = 60.0, 2.0
#: What a bridge says that waits for a credential of its own.
_NOT_SET_UP = "not_set_up"
#: A number as Signal and as WhatsApp write one.
_PHONE = re.compile(r"(\+\d{8,15}|\d{8,15}@s\.whatsapp\.net)")


def account_label(identity: Any) -> str | None:
    """A phone by its last four digits. The other platforms' bridges tell ids and no names."""
    for form in sorted(getattr(identity, "aliases", ())):
        if phone := _PHONE.fullmatch(form):
            return f"… {phone[1].partition('@')[0][-4:]}"
    return None


def kept_at_host(
    services: Sequence[KnownService], held: Mapping[str, str], registry: Any,
) -> dict[str, str | None]:
    """Which of `services` the host's files hold the credential of, with its account's name. A
    platform that is on has its own at its bridge, unless that says that it waits for one."""
    kept: dict[str, str | None] = {}
    for service in services:
        if service.host_keys:
            if any(held.get(name) for name in service.host_keys):
                kept[service.id] = None
        elif service.enabled and registry.states.get(service.id) != _NOT_SET_UP:
            kept[service.id] = account_label(registry.identities.get(service.id))
    return kept


class Connecting:
    """Runs for as long as Nora does. Without `custody` it only says what stands at the host.
    `changed` is called after each round."""

    def __init__(
        self, desk: ConnectionDesk, services: Sequence[KnownService],
        at_host: Callable[[], Mapping[str, str | None]], *,
        custody: CredentialCustody | None = None, trials: Mapping[str, Trial] | None = None,
        changed: Callable[[], Awaitable[None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._desk, self._at_host, self._sleep = desk, at_host, sleep
        self._services = {service.id: service for service in services}
        self._custody, self._trials, self._changed = custody, trials or {}, changed
        self._said: Mapping[str, str | None] | None = None

    async def run(self) -> None:
        while True:
            try:
                await self.once()
            except Exception as exc:  # noqa: BLE001 — its text may quote a row
                log.warning("the connections could not be kept (%s)", type(exc).__name__)
            await self._sleep(_HOST_SECONDS if self._custody is None else _ASKED_SECONDS)

    async def once(self) -> None:
        """Say what stands at the host, then carry out what was asked, the oldest first."""
        kept = self._at_host()
        if kept != self._said:
            await self._desk.say_at_host(kept)
            self._said = kept
        if self._custody is None:
            return
        for asked in await self._desk.open_attempts():
            try:
                await self._carry_out(asked, self._custody)
            except Exception as exc:  # noqa: BLE001 — the next one still has its turn
                log.warning("%s of %s waits (%s)", asked.kind, asked.service, type(exc).__name__)
        if self._changed is not None:
            await self._changed()

    async def _carry_out(self, asked: Attempt, custody: CredentialCustody) -> None:
        service = self._services.get(asked.service)
        name = None if service is None or not service.asks else service.asks[0]
        given = name if asked.kind == GIVE else None
        if asked.service in (self._said or {}):
            await self._desk.refuse_attempt(asked, "at_host", name=given)
        elif service is None or not service.connects or name is None:
            await self._desk.refuse_attempt(asked, "not_offered", name=given)
        elif asked.lapsed:
            await self._desk.refuse_attempt(asked, "lapsed", name=given)
        elif asked.kind == GIVE:
            if asked.state != "answered":  # then somebody has to say that it is meant
                await self._try(asked, service, name, custody)
        elif asked.kind in (ACCEPT, LEAVE):
            await self._decide(asked, service, name)
        else:
            refused = (await self._desk.end_connection(asked, name) if asked.kind == END else
                       await self._desk.set_paused(asked, paused=asked.kind == PAUSE))
            await self._told(asked, refused)

    async def _try(
        self, asked: Attempt, service: KnownService, name: str, custody: CredentialCustody,
    ) -> None:
        """Have the service say whether it takes what was given, and whose account it is."""
        await self._desk.come_to(asked, "trying")
        try:
            candidate = await custody.open_credential(
                service.id, name, by=CredentialActor(process="main"), state="candidate")
        except NoCredentialError:
            return await self._told(asked, "waiting", name)
        except CredentialError as exc:
            log.error("what was given for %s does not open (%s)", service.id, type(exc).__name__)
            return await self._told(asked, "failed", name)
        if candidate.version != asked.id:  # another was there before it, so it was never kept
            return await self._told(asked, "waiting", name)
        never_log(candidate.value.reveal())
        try:
            tried = await self._trials[service.id](candidate.value)
        except Exception as exc:  # noqa: BLE001 — its text may quote the value; asked once
            log.error("trying %s broke (%s)", service.id, type(exc).__name__)
            tried = Tried("failed")
        if tried.end != "works" or (service.names_account and tried.account is None):
            return await self._told(
                asked, "failed" if tried.end == "works" else tried.end, name)
        if tried.account is not None and await self._desk.account_on_record(service.id) is None:
            return await self._desk.come_to(asked, "answered", tried.account)
        await self._told(asked, await self._desk.put_in_use(asked, name, tried.account), name)

    async def _decide(self, asked: Attempt, service: KnownService, name: str) -> None:
        """A first account counts once somebody who may choose it said that this one is meant."""
        target = await self._desk.attempt_of(str(asked.asked.get("trying")))
        if (target is None or target.outcome or target.lapsed or target.kind != GIVE
                or target.service != service.id):
            return await self._told(asked, "no_such_attempt")
        if asked.kind == LEAVE:
            await self._desk.leave_attempt(asked, target, name)
            return await self._told(asked, None)
        if asked.asked.get("everything") is not True:
            return await self._told(asked, "not_allowed")
        account = target.account
        if target.state != "answered" or account is None or (
                account.name != asked.asked.get("account")):
            return await self._told(asked, "no_such_attempt")
        refused = await self._desk.put_in_use(target, name, account, accepted=asked)
        if refused is not None:
            await self._told(target, refused, name)
        await self._told(asked, refused)

    async def _told(
        self, asked: Attempt, refused: ConnectionRefusal | None, name: str | None = None,
    ) -> None:
        if refused is not None:
            await self._desk.refuse_attempt(asked, refused, name=name)
        log.info("%s of %s: %s", asked.kind, asked.service, refused or "done")


def connecting(
    cfg: Any, engine: Any, registry: Any, keys: OutsideCustody | None = None,
) -> Connecting:
    """The loop over this Nora's own services, with the custody of what was given to her."""
    services = known_services(cfg)

    def _kept() -> dict[str, str | None]:
        return kept_at_host(services, cfg.credentials, registry)

    if keys is None:
        return Connecting(ConnectionDesk(engine), services, _kept)
    return Connecting(keys.desk, services, _kept, custody=keys.custody, trials=trials(cfg),
                      changed=keys.keyring.refresh)
