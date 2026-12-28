"""The keys of providers that were given to Nora, as her main process holds them: in memory alone,
opened when they change, and asked for at each call, so that a new one counts without a start."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nora.app.known_services import known_services
from nora.app.own_credential_api import OwnCredentials
from nora.app.startup import StartupError
from nora.domain.connections import KnownService, NoOutsideKeyError, OutsideKey
from nora.domain.credentials import (
    CredentialActor,
    CredentialError,
    MasterKeyError,
    NoCredentialError,
    SecretValue,
)
from nora.infra.credentials import FileMasterKey
from nora.infra.sql.connections import ConnectionDesk
from nora.infra.sql.credentials import CredentialCustody
from nora.obs.logging import never_log

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.given_keys")

_MAIN = CredentialActor(process="main")


@dataclass(frozen=True)
class _Held:
    """`value` is None for a version that does not open, which is not tried again."""

    version: str
    value: SecretValue | None


class GivenKeyring:
    """`services` are those whose user is this process."""

    def __init__(
        self, custody: CredentialCustody, desk: ConnectionDesk, services: Sequence[KnownService],
    ) -> None:
        self._custody, self._desk = custody, desk
        self._held: dict[str, _Held] = {}
        self._asks: dict[str, OutsideKey] = {
            service.id: self._asker(service.id) for service in services}

    def _asker(self, service: str) -> OutsideKey:
        async def _ask() -> str:
            held = self._held.get(service)
            if held is None or held.value is None:
                raise NoOutsideKeyError(f"{service} has no key: none was given, or it is paused")
            return held.value.reveal()

        return _ask

    def version(self, service: str) -> str | None:
        """What names the key `service` has now, or None while it has none that opens."""
        held = self._held.get(service)
        return None if held is None or held.value is None else held.version

    def given(self, service: str) -> OutsideKey | None:
        """What tells the key of `service` at each call; None for one that is not used here."""
        return self._asks.get(service)

    async def refresh(self) -> None:
        """Take what changed. One that does not open is as good as none, and is tried again only
        when another takes its place."""
        used = await self._desk.in_use()
        for service in self._asks:
            now = used.get(service)
            if now is None or now.paused:
                self._held.pop(service, None)
                continue
            held = self._held.get(service)
            if held is not None and held.version == now.version:
                continue
            self._held.pop(service, None)
            try:
                opened = await self._custody.open_credential(service, now.name, by=_MAIN)
            except NoCredentialError:
                continue  # removed at this moment
            except CredentialError as exc:
                log.error("the key of %s does not open (%s)", service, type(exc).__name__)
                self._held[service] = _Held(now.version, None)
                continue
            never_log(opened.value.reveal())
            self._held[service] = _Held(opened.version, opened.value)


@dataclass(frozen=True)
class OutsideCustody:
    """What the main process holds to open and hand out what was given to her."""

    custody: CredentialCustody
    desk: ConnectionDesk
    keyring: GivenKeyring
    own: OwnCredentials


async def outside_custody(cfg: Config, engine: AsyncEngine) -> OutsideCustody | None:
    """The custody `[custody]` describes, with its keys opened, or None while that is off. From
    then on `cfg` tells the given keys. A master key that cannot be read stops the start: without
    it none would open, and what is given meanwhile would be turned away."""
    settings = cfg.custody
    if settings.master_key_file is None:
        return None
    try:
        keys = [FileMasterKey.read(path) for path in (
            settings.master_key_file, settings.former_key_file) if path is not None]
    except MasterKeyError as exc:
        raise StartupError(f"[custody] {exc}") from None
    if keys[0].public_half.text != settings.public_key:
        raise StartupError("[custody] public_key is not the public half of the master key: what "
                           "is given would never open")
    custody = CredentialCustody(engine, instance=settings.instance, keys=keys)
    if settings.former_key_file is not None:
        log.info("%d credentials were locked anew", await custody.relock_credentials(by=_MAIN))
    desk = ConnectionDesk(engine, custody)
    keyring = GivenKeyring(custody, desk, [
        service for service in known_services(cfg) if service.connects and service.host_keys])
    await keyring.refresh()
    cfg.use_given_keys(keyring.given)
    return OutsideCustody(custody, desk, keyring, OwnCredentials(custody, desk))
