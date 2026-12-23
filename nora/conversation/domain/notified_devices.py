"""The devices a person lets be told that Nora wrote (docs/design/web/chat.md «Notifications»).

A device is one browser of one session: it is told only while that session lives. The address
is the browser's own, and whoever knows it can ring that browser, so it is never shown or logged."""

from __future__ import annotations

import ipaddress
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

DeviceKind = Literal["add_notified_device", "renew_notified_device", "remove_notified_device"]
ADD_DEVICE: DeviceKind = "add_notified_device"
RENEW_DEVICE: DeviceKind = "renew_notified_device"
REMOVE_DEVICE: DeviceKind = "remove_notified_device"

ADDRESS_MAX_CHARS = 2048
LABEL_MAX_CHARS = 80
#: How often one line is tried on a device whose push service is away, the first included.
TRIES = 3
#: A line she wrote longer ago than this, in seconds, is not told any more.
LATE_SECONDS = 3600.0

#: How sending one notice ended: taken by the push service, the registration is no longer valid,
#: the service is away and took nothing, it or this side refused, or nobody can say.
Sent = Literal["told", "gone", "away", "refused", "uncertain"]

#: The ids of a person's live sessions; None when they cannot be read.
LiveSessions = Callable[[str], Awaitable[frozenset[str] | None]]


def valid_address(address: str) -> bool:
    """Whether a registration's address may be stored: https on its own port, naming no user and
    no private number. A name is judged again where it is connected to."""
    if len(address) > ADDRESS_MAX_CHARS or not address.isascii() or any(
        ch.isspace() or not ch.isprintable() for ch in address
    ):
        return False
    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname
    if (parts.scheme != "https" or not host or port not in (None, 443) or parts.fragment
            or parts.username is not None or parts.password is not None):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host


@dataclass(frozen=True)
class NotifiedDevice:
    """One device as its person sees it."""

    id: UUID
    session_id: str
    label: str
    added_at: datetime


@dataclass(frozen=True)
class DeviceOperation:
    """One recorded change of a person's devices; `device` is the one added or named."""

    actor: str
    id: UUID
    kind: DeviceKind
    digest: str
    device: UUID
    outcome: Literal["complete", "rejected"]
    recorded_at: datetime
    reason: Literal["no_such_device"] | None = None


@dataclass(frozen=True)
class OwedNotice:
    """A device that is owed a notice of `line`, her newest one, after `tries` tries of it.
    `looking`: its person has the portal open."""

    device: UUID
    person_id: str
    session_id: str
    address: str = field(repr=False)
    line: int
    tries: int
    looking: bool


class NotifiedDevices(Protocol):
    """The devices and the records of the operations that changed them."""

    async def of_person(self, person_id: str) -> tuple[NotifiedDevice, ...]:
        """The person's devices, oldest first."""
        ...

    async def add(
        self, *, actor: str, operation_id: UUID, digest: str, session_id: str, address: str,
        label: str, public_key: str,
    ) -> DeviceOperation:
        """Record the operation with its effect, or return the record its identity already has.
        A browser is known by its session or its address: the actor's own keeps its device, and
        another person's gives way."""
        ...

    async def renew(
        self, *, actor: str, operation_id: UUID, digest: str, session_id: str, device: UUID,
        address: str, public_key: str,
    ) -> DeviceOperation:
        """Likewise, the new address of the device of this very session. Any other device, or an
        address that another holds, is recorded as no such device."""
        ...

    async def remove(
        self, *, actor: str, operation_id: UUID, digest: str, device: UUID,
    ) -> DeviceOperation:
        """Likewise; a device that is not the actor's is recorded as no such device."""
        ...

    async def operation(self, actor: str, operation_id: UUID) -> DeviceOperation | None: ...


class OwedNotices(Protocol):
    """What the sender reads and settles. Every change names the line and the tries it read, so
    of two senders one acts, and a newer line stays owed."""

    async def owed(
        self, *, public_key: str, limit: int, except_for: frozenset[str] = frozenset(),
    ) -> tuple[OwedNotice, ...]:
        """Who is owed a notice now of a line not older than `LATE_SECONDS`, except the people
        in `except_for`."""
        ...

    async def settle(self, owed: OwedNotice) -> None:
        """Owe nothing for this line: its person sees it, or may not be told."""
        ...

    async def claim(self, owed: OwedNotice) -> bool:
        """Take the try before it is made; False when somebody else did or the portal has been
        opened. A try nobody reports on is never made again."""
        ...

    async def told(self, owed: OwedNotice) -> None:
        """The claimed try is over and no other is owed."""
        ...

    async def owe_again(self, owed: OwedNotice, *, seconds: float) -> None:
        """The push service took nothing: try once more after `seconds`."""
        ...

    async def forget(self, owed: OwedNotice) -> None:
        """Forget the device whose address is no longer valid, unless it has a new one."""
        ...

    async def forget_sessions(self, person_id: str, session_id: str | None = None) -> None:
        """Forget the device of one ended session, or of all of a person's."""
        ...


class StoredSessions(Protocol):
    """What the sweep reads and forgets."""

    async def sessions(self) -> dict[str, frozenset[str]]:
        """The sessions that have a device, by their person."""
        ...

    async def forget_sessions(self, person_id: str, session_id: str | None = None) -> None: ...

    async def forget_other_keys(self, public_key: str) -> None:
        """Forget the devices registered for another key pair, which no notice can reach."""
        ...


class OpenPortals(Protocol):
    """Which portals are looked at, stored for the process that sends."""

    async def opened(self, connection: UUID, person_id: str, *, seconds: float) -> None:
        """This connection is open, for `seconds` unless it is said again."""
        ...

    async def closed(self, connection: UUID) -> None: ...


class PushService(Protocol):
    """Rings one registered browser, with no word in it."""

    async def ring(self, address: str) -> Sent: ...
