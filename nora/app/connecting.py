"""The main process's part of the connections (docs/design/system/connections.md): it says which
of them stand at the host, and carries out what the public door recorded."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from nora.app.known_services import known_services
from nora.domain.connections import KnownService
from nora.infra.sql.connections import ConnectionDesk

log = logging.getLogger("nora.app.connecting")

#: How often the host's credentials are looked at, in seconds.
_HOST_SECONDS = 60.0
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
    """Runs for as long as Nora does."""

    def __init__(
        self, desk: ConnectionDesk, at_host: Callable[[], Mapping[str, str | None]], *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._desk, self._at_host, self._sleep = desk, at_host, sleep
        self._said: Mapping[str, str | None] | None = None

    async def run(self) -> None:
        while True:
            try:
                await self.once()
            except Exception as exc:  # noqa: BLE001 — its text may quote a row
                log.warning("the connections could not be kept (%s)", type(exc).__name__)
            await self._sleep(_HOST_SECONDS)

    async def once(self) -> None:
        kept = self._at_host()
        if kept != self._said:
            await self._desk.say_at_host(kept)
            self._said = kept


def connecting(cfg: Any, engine: Any, registry: Any) -> Connecting:
    """The loop over this Nora's own services."""
    services = known_services(cfg)
    return Connecting(
        ConnectionDesk(engine),
        lambda: kept_at_host(services, cfg.credentials, registry))
