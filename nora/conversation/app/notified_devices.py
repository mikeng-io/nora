"""A person's own notified devices: reading them, adding this browser, storing the new address its
push service gave it, and removing one."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, TypeVar
from uuid import UUID

from nora.conversation.domain.notified_devices import (
    ADD_DEVICE,
    REMOVE_DEVICE,
    RENEW_DEVICE,
    DeviceKind,
    DeviceOperation,
    LiveSessions,
    NotifiedDevice,
    NotifiedDevices,
)
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    operation_digest,
)

log = logging.getLogger("nora.conversation.notified_devices")

T = TypeVar("T")
_SOURCE = "conversation.notified_devices"
_SELF = Scope(kind=ScopeKind.SELF)

DeviceReason = Literal["no_such_device", "operation_conflict"]


@dataclass(frozen=True)
class DeviceAnswer:
    """One operation on a person's devices as its actor reads it."""

    id: UUID
    kind: DeviceKind
    device: UUID | None
    outcome: OperationOutcome
    recorded_at: datetime
    reason: DeviceReason | None = None


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _shown(record: DeviceOperation) -> DeviceAnswer:
    return DeviceAnswer(record.id, record.kind, record.device, OperationOutcome(record.outcome),
                        record.recorded_at, record.reason)


class DeviceNotifications:
    """What a person reads and changes of their devices. Without `public_key` notifications are
    off: adding or renewing a device is unsupported, and what is stored can still be read
    and removed."""

    def __init__(
        self, *, devices: NotifiedDevices, live_sessions: LiveSessions, public_key: str | None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._devices = devices
        self._live_sessions = live_sessions
        self._public_key = public_key
        self._clock = clock

    def _read(self, outcome: ReadOutcome, payload: T | None = None) -> Read[T]:
        failed = outcome is ReadOutcome.UNAVAILABLE
        return Read(outcome=outcome, payload=payload, observed_at=self._clock(), source=_SOURCE,
                    scope=_SELF, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    def _answer(
        self, outcome: OperationOutcome, payload: DeviceAnswer | None = None,
    ) -> OperationAnswer[DeviceAnswer]:
        failed = outcome is OperationOutcome.UNAVAILABLE
        return OperationAnswer(
            outcome=outcome, payload=payload, observed_at=self._clock(), source=_SOURCE,
            scope=_SELF, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    async def list_devices(self, caller: Caller) -> Read[Page[NotifiedDevice]]:
        """The caller's devices whose session still lives, oldest first."""
        found = await self._own(caller)
        if found is None:
            return self._read(ReadOutcome.UNAVAILABLE)
        return self._read(ReadOutcome.OK, Page(items=found, order="added_at,id"))

    async def device(self, caller: Caller, device_id: str) -> Read[NotifiedDevice]:
        """One of them; anyone else's and an unknown id alike are nothing found."""
        found = await self._own(caller)
        if found is None:
            return self._read(ReadOutcome.UNAVAILABLE)
        one = next((item for item in found if str(item.id) == device_id), None)
        return self._read(ReadOutcome.NOTHING_FOUND if one is None else ReadOutcome.OK, one)

    async def _own(self, caller: Caller) -> tuple[NotifiedDevice, ...] | None:
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return None
        try:
            stored = await self._devices.of_person(caller.person_id)
            live = await self._live_sessions(caller.person_id)
        except Exception as exc:  # noqa: BLE001 — unknown, never empty; names no person
            log.error("notified devices unavailable: error=%s", type(exc).__name__)
            return None
        if live is None:
            return None
        return tuple(item for item in stored if item.session_id in live)

    async def add(
        self, caller: Caller, *, operation_id: UUID, address: str, label: str,
    ) -> OperationAnswer[DeviceAnswer]:
        """Let the browser that asks be told, for as long as its session lives."""
        actor, session, key = caller.person_id, caller.session_id, self._public_key
        if caller.kind is not CallerKind.PERSON or actor is None:
            return self._answer(OperationOutcome.UNAVAILABLE)
        if key is None or session is None:  # a client with no session of its own is no browser
            return self._answer(OperationOutcome.UNSUPPORTED)
        digest = operation_digest({"kind": ADD_DEVICE, "address": address, "label": label})
        return await self._submit(operation_id, ADD_DEVICE, digest, lambda: self._while_live(
            actor, session, lambda: self._devices.add(
                actor=actor, operation_id=operation_id, digest=digest, session_id=session,
                address=address, label=label, public_key=key)))

    async def renew(
        self, caller: Caller, *, operation_id: UUID, device: UUID, address: str,
    ) -> OperationAnswer[DeviceAnswer]:
        """Store the address a browser was given in place of its last one, for its own device."""
        actor, session, key = caller.person_id, caller.session_id, self._public_key
        if caller.kind is not CallerKind.PERSON or actor is None:
            return self._answer(OperationOutcome.UNAVAILABLE)
        if key is None or session is None:
            return self._answer(OperationOutcome.UNSUPPORTED)
        digest = operation_digest(
            {"kind": RENEW_DEVICE, "device": str(device), "address": address})
        return await self._submit(operation_id, RENEW_DEVICE, digest, lambda: self._while_live(
            actor, session, lambda: self._devices.renew(
                actor=actor, operation_id=operation_id, digest=digest, session_id=session,
                device=device, address=address, public_key=key)))

    async def _while_live(
        self, actor: str, session: str, apply: Callable[[], Awaitable[DeviceOperation]],
    ) -> DeviceOperation | None:
        """The session is asked about again right before the change it is to hold."""
        live = await self._live_sessions(actor)
        return None if live is None or session not in live else await apply()

    async def remove(
        self, caller: Caller, *, operation_id: UUID, device: UUID,
    ) -> OperationAnswer[DeviceAnswer]:
        """Tell one of the caller's own devices no more."""
        actor = caller.person_id
        if caller.kind is not CallerKind.PERSON or actor is None:
            return self._answer(OperationOutcome.UNAVAILABLE)
        digest = operation_digest({"kind": REMOVE_DEVICE, "device": str(device)})
        return await self._submit(operation_id, REMOVE_DEVICE, digest, lambda: self._devices.remove(
            actor=actor, operation_id=operation_id, digest=digest, device=device))

    async def _submit(
        self, operation_id: UUID, kind: DeviceKind, digest: str,
        apply: Callable[[], Awaitable[DeviceOperation | None]],
    ) -> OperationAnswer[DeviceAnswer]:
        try:
            record = await apply()
        except Exception as exc:  # noqa: BLE001 — sent again, it finds its record or applies once
            log.error("notified device operation failed: kind=%s error=%s", kind,
                      type(exc).__name__)
            record = None
        if record is None:
            return self._answer(OperationOutcome.UNAVAILABLE)
        if record.kind != kind or record.digest != digest:
            return self._answer(OperationOutcome.REJECTED, DeviceAnswer(
                operation_id, kind, None, OperationOutcome.REJECTED, self._clock(),
                "operation_conflict"))
        return self._answer(OperationOutcome(record.outcome), _shown(record))

    async def operation(self, caller: Caller, operation_id: str) -> Read[DeviceAnswer]:
        """The caller's own record; anyone else's identity is nothing found."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return self._read(ReadOutcome.UNAVAILABLE)
        try:
            parsed = UUID(operation_id)
        except ValueError:
            return self._read(ReadOutcome.NOTHING_FOUND)
        try:
            record = await self._devices.operation(caller.person_id, parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("notified device operation unread: error=%s", type(exc).__name__)
            return self._read(ReadOutcome.UNAVAILABLE)
        if record is None:
            return self._read(ReadOutcome.NOTHING_FOUND)
        return self._read(ReadOutcome.OK, _shown(record))
