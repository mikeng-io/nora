"""The main process's part of the connections (docs/design/system/connections.md): it says which
of them stand at the host, and carries out what the public door recorded."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from types import MappingProxyType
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
    OutsideAccount,
)
from nora.domain.credentials import CredentialActor, CredentialError, NoCredentialError
from nora.infra.sql.connections import Attempt, ConnectionDesk, InUse
from nora.infra.sql.credentials import CredentialCustody
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.logging import never_log

log = logging.getLogger("nora.app.connecting")

#: How often the host's credentials are looked at, and what somebody asked where that can be done,
#: in seconds.
_HOST_SECONDS, _ASKED_SECONDS = 60.0, 2.0
#: What a bridge says that waits for a credential of its own.
_NOT_SET_UP, _LIVE = "not_set_up", "live"
#: A number as Signal and as WhatsApp write one.
_PHONE = re.compile(r"(\+\d{8,15}|\d{8,15}@s\.whatsapp\.net)")


def account_label(identity: Any) -> str | None:
    """A phone by its last four digits. The other platforms' bridges tell ids and no names."""
    for form in sorted(getattr(identity, "aliases", ())):
        if phone := _PHONE.fullmatch(form):
            return f"… {phone[1].partition('@')[0][-4:]}"
    return None


def linked_account(identity: Any) -> OutsideAccount:
    """Whose account a phone linked, by what the platform says."""
    return OutsideAccount(identity.primary, account_label(identity))


def linked_by_phone(
    services: Sequence[KnownService], registry: Any,
) -> dict[str, OutsideAccount]:
    """The accounts among `services` that a phone links here and that are in use."""
    return {service.id: linked_account(registry.identities[service.id]) for service in services
            if service.relinks and registry.states.get(service.id) == _LIVE
            and service.id in registry.identities}


def kept_at_host(
    services: Sequence[KnownService], held: Mapping[str, str], registry: Any,
    said: Mapping[str, bool] = MappingProxyType({}), used: Collection[str] = (),
) -> dict[str, str | None]:
    """Which of `services` the host's files hold the credential of, with its account's name. What is
    in use here (`used`) is not. `said` is a bridge's own word."""
    kept: dict[str, str | None] = {}
    for service in services:
        if service.host_keys:
            if any(held.get(name) for name in service.host_keys):
                kept[service.id] = None
            continue
        state = registry.states.get(service.id)
        # One that can be given here is only the host's by its bridge's word, or while it is live
        # and nobody said otherwise: a bridge out of reach may have none.
        at_host = state != _NOT_SET_UP if not service.connects else (
            service.id not in used and said.get(service.id, state == _LIVE))
        if service.enabled and at_host:
            kept[service.id] = account_label(registry.identities.get(service.id))
    return kept


class SetAside:
    """Closes a platform that somebody paused or ended, and opens it again. Either may be asked
    for as often as one likes."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self._opening: dict[str, asyncio.Task[None] | None] = {}

    def close(self, platform: str) -> None:
        opening = self._opening.get(platform)
        if opening is not None:
            opening.cancel()  # it was paused again before it was open
        elif platform not in self._registry.adapters or not self._registry.is_live(platform):
            return  # looked after since the start
        self._registry.set_aside(platform)
        self._opening[platform] = None

    def open(self, platform: str) -> None:
        if platform in self._opening and self._opening[platform] is None:
            self._opening[platform] = asyncio.create_task(self._registry.recover(platform))


class Connecting:
    """Runs for as long as Nora does. Without `custody` it only says what stands at the host.
    `linked` tells which accounts a phone linked; `changed` is called after each round; `bridges`
    is what each said of itself: whether it has the host's."""

    def __init__(
        self, desk: ConnectionDesk, services: Sequence[KnownService],
        at_host: Callable[[Collection[str]], Mapping[str, str | None]], *,
        custody: CredentialCustody | None = None, trials: Mapping[str, Trial] | None = None,
        changed: Callable[[], Awaitable[None]] | None = None,
        platforms: SetAside | None = None, bridges: dict[str, bool] | None = None,
        linked: Callable[[], Mapping[str, OutsideAccount]] = dict,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._desk, self._at_host, self._sleep = desk, at_host, sleep
        self._services = {service.id: service for service in services}
        self._custody, self._trials, self._changed = custody, trials or {}, changed
        self._platforms = platforms
        self._bridges = {} if bridges is None else bridges
        self._linked = linked
        self._said: Mapping[str, str | None] | None = None
        self._said_linked: Mapping[str, OutsideAccount] = {}

    async def run(self) -> None:
        while True:
            try:
                await self.once()
            except Exception as exc:  # noqa: BLE001 — its text may quote a row
                log.warning("the connections could not be kept (%s)", type(exc).__name__)
            await self._sleep(_HOST_SECONDS if self._custody is None else _ASKED_SECONDS)

    async def once(self) -> None:
        """Say what stands at the host, then carry out what was asked, the oldest first."""
        used = {} if self._custody is None else await self._desk.in_use()
        kept, linked = self._at_host(used), self._linked()
        if (kept, linked) != (self._said, self._said_linked):
            await self._desk.say_at_host(kept, linked)
            self._said, self._said_linked = kept, linked
        if self._custody is None:
            return
        for asked in await self._desk.open_attempts():
            try:
                await self._carry_out(asked, self._custody)
            except Exception as exc:  # noqa: BLE001 — the next one still has its turn
                log.warning("%s of %s waits (%s)", asked.kind, asked.service, type(exc).__name__)
        if self._platforms is not None:
            self._keep_open(self._platforms, await self._desk.in_use())
        if self._changed is not None:
            await self._changed()

    def _keep_open(self, platforms: SetAside, used: Mapping[str, InUse]) -> None:
        """Open what has a credential, here or at the host, and close what is paused or has none."""
        # Each round anew: a start forgets it, and a bridge may say later that it has the host's.
        kept = self._at_host(used)
        for service in self._services.values():
            if not (service.connects and service.names_account):
                continue
            now = used.get(service.id)
            if (service.id in kept) if now is None else not now.paused:
                platforms.open(service.id)
            else:
                platforms.close(service.id)

    async def _carry_out(self, asked: Attempt, custody: CredentialCustody) -> None:
        service = self._services.get(asked.service)
        name = None if service is None or not service.asks else service.asks[0]
        # One in use here can be paused and ended whatever its bridge says; another beside the
        # host's would never be used.
        if asked.service in (self._said or {}) or (
                asked.kind == GIVE and self._bridges.get(asked.service)):
            await self._desk.refuse_attempt(asked, "at_host")
        elif service is None or not service.connects or name is None:
            await self._desk.refuse_attempt(asked, "not_offered")
        elif asked.lapsed:
            await self._desk.refuse_attempt(asked, "lapsed")
        elif asked.kind == GIVE:
            if asked.state != "answered":  # then somebody has to say that it is meant
                await self._try(asked, service, name, custody)
        elif asked.kind in (ACCEPT, LEAVE):
            await self._decide(asked, service, name, custody)
        else:
            refused = (await self._desk.end_connection(asked, name) if asked.kind == END else
                       await self._desk.set_paused(asked, paused=asked.kind == PAUSE))
            await self._told(asked, refused)
            if refused is None and asked.kind == END:
                # What it had was given here, until it says otherwise.
                self._bridges.setdefault(service.id, False)

    async def _try(
        self, asked: Attempt, service: KnownService, name: str, custody: CredentialCustody,
    ) -> None:
        """Have the service say whether it takes what was given, and whose account it is."""
        await self._desk.come_to(asked, "trying")
        tried = await self._tried(asked, service, name, custody)
        if isinstance(tried, str):
            return await self._told(asked, tried)
        if tried.account is not None and await self._desk.account_on_record(service.id) is None:
            return await self._desk.come_to(asked, "answered", tried.account)
        await self._told(asked, await self._desk.put_in_use(asked, name, tried.account))

    async def _tried(
        self, asked: Attempt, service: KnownService, name: str, custody: CredentialCustody,
    ) -> Tried | ConnectionRefusal:
        try:
            candidate = await custody.open_credential(
                service.id, name, by=CredentialActor(process="main"), state="candidate")
        except NoCredentialError:
            return "waiting"
        except CredentialError as exc:
            log.error("what was given for %s does not open (%s)", service.id, type(exc).__name__)
            return "failed"
        if candidate.version != asked.id:  # another was there before it, so it was never kept
            return "waiting"
        never_log(candidate.value.reveal())
        try:
            tried = await self._trials[service.id](candidate.value)
        except Exception as exc:  # noqa: BLE001 — its text may quote the value; asked once
            log.error("trying %s broke (%s)", service.id, type(exc).__name__)
            return "failed"
        if tried.end != "works":
            return tried.end
        return "failed" if service.names_account and tried.account is None else tried

    async def _decide(
        self, asked: Attempt, service: KnownService, name: str, custody: CredentialCustody,
    ) -> None:
        """A first account counts once somebody who may choose it said that this one is meant."""
        target = await self._desk.attempt_of(str(asked.asked.get("trying")))
        if (target is None or target.outcome or target.lapsed or target.kind != GIVE
                or target.service != service.id):
            return await self._told(asked, "no_such_attempt")
        if asked.kind == LEAVE:
            await self._desk.leave_attempt(asked, target)
            return await self._told(asked, None)
        if asked.asked.get("everything") is not True:
            return await self._told(asked, "not_allowed")
        # The service says once more whose account it is: its answer may be old, and the row it
        # stands in is no safer than the rights on that table.
        tried = await self._tried(target, service, name, custody)
        if isinstance(tried, str):
            await self._told(target, tried)
            return await self._told(asked, tried)
        if tried.account is None or tried.account.name != asked.asked.get("account"):
            return await self._told(asked, "no_such_attempt")
        refused = await self._desk.put_in_use(target, name, tried.account, accepted=asked)
        if refused is not None:
            await self._told(target, refused)
        await self._told(asked, refused)

    async def _told(self, asked: Attempt, refused: ConnectionRefusal | None) -> None:
        if refused is not None:
            await self._desk.refuse_attempt(asked, refused)
        log.info("%s of %s: %s", asked.kind, asked.service, refused or "done")


def connecting(
    cfg: Any, engine: Any, registry: Any, keys: OutsideCustody | None = None,
) -> Connecting:
    """The loop over this Nora's own services, with the custody of what was given to her."""
    services = known_services(cfg)

    bridges = {} if keys is None else keys.own.at_host
    linked = functools.partial(linked_by_phone, services, registry)

    def _kept(used: Collection[str]) -> dict[str, str | None]:
        return kept_at_host(services, cfg.credentials, registry, bridges, used)

    if keys is None:
        return Connecting(ConnectionDesk(engine), services, _kept, linked=linked)
    return Connecting(keys.desk, services, _kept, custody=keys.custody, trials=trials(cfg),
                      changed=keys.keyring.refresh, platforms=SetAside(registry), bridges=bridges,
                      linked=linked)


def up_unless_set_aside(engine: Any) -> Callable[[str], Awaitable[bool]]:
    """Whether a platform was up by Nora's own record, so that one without an account lost it. One
    that somebody paused or disconnected here did not."""
    record, desk = SqlSourceHealthLog(engine), ConnectionDesk(engine)

    async def _was_up(platform: str) -> bool:
        return not await desk.stopped_here(platform) and await record.was_up(platform)

    return _was_up
