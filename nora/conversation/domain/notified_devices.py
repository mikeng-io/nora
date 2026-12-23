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

DeviceKind = Literal["add_notified_device", "remove_notified_device"]
ADD_DEVICE: DeviceKind = "add_notified_device"
REMOVE_DEVICE: DeviceKind = "remove_notified_device"

ADDRESS_MAX_CHARS = 2048
LABEL_MAX_CHARS = 80
#: How often one line is tried on a device whose push service is away, the first included.
TRIES = 3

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
    since: datetime


@dataclass(frozen=True)
class DeviceOperation:
    """One recorded change of a person's devices; `device` is the one added or named."""

    actor: str
    id: UUID
    kind: DeviceKind
    digest: str
    device: UUID
    outcome: Literal["complete", "rejected"]
    reason: Literal["no_such_device"] | None = None


@dataclass(frozen=True)
class OwedNotice:
    """A device with a line of Nora's it was not told of, or one whose push service was away.
    `line` is her newest line, `told_through` and `tries` what the device's row said."""

    device: UUID
    person_id: str
    session_id: str
    address: str = field(repr=False)
    line: int
    told_through: int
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
        One device per session and per address; the same three together keep their device."""
        ...

    async def remove(
        self, *, actor: str, operation_id: UUID, digest: str, device: UUID,
    ) -> DeviceOperation:
        """Likewise; a device that is not the actor's is recorded as no such device."""
        ...

    async def operation(self, actor: str, operation_id: UUID) -> DeviceOperation | None: ...


class OwedNotices(Protocol):
    """What the sender reads and settles. Every change names what it read, so of two senders one
    acts."""

    async def owed(self, *, public_key: str, limit: int) -> tuple[OwedNotice, ...]: ...

    async def settle(self, owed: OwedNotice) -> None:
        """Owe the device nothing up to `line`: its person saw it, or may not be told."""
        ...

    async def claim(self, owed: OwedNotice) -> bool:
        """Take the one try that is owed, before it is made; False when somebody else did or the
        portal has been opened."""
        ...

    async def owe_again(self, owed: OwedNotice, *, seconds: float) -> None:
        """The push service took nothing: try once more after `seconds`."""
        ...

    async def forget(self, device: UUID) -> None: ...

    async def sessions(self) -> dict[str, dict[str, UUID]]:
        """Every device by its person and its session."""
        ...

    async def forget_other_keys(self, public_key: str) -> int:
        """Forget the devices registered for another key pair, which no notice can reach."""
        ...


class PushService(Protocol):
    """Rings one registered browser, with no word in it."""

    async def ring(self, address: str) -> Sent: ...
