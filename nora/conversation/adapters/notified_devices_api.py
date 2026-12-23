"""Routes for `management` `notification-keys` and `notified-devices` on Nora's API, and the two
operations that add this browser and remove a device."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from nora.conversation.app.notified_devices import (
    DeviceAnswer,
    DeviceNotifications,
    DeviceReason,
    NotificationKey,
)
from nora.conversation.domain.notified_devices import (
    ADD_DEVICE,
    ADDRESS_MAX_CHARS,
    LABEL_MAX_CHARS,
    REMOVE_DEVICE,
    DeviceKind,
    NotifiedDevice,
    valid_address,
)
from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
)
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

_PERSON = frozenset({CallerKind.PERSON})


class NotificationKeyItem(BaseModel):
    """The public key a browser registers for, as its `applicationServerKey`: base64url without
    padding. None is listed while notifications are off."""

    id: str
    public_key: str


class NotifiedDeviceItem(BaseModel):
    """One of the asking person's browsers that is told when Nora writes to the portal and
    nobody looks at it. `current` is the one that asks."""

    id: str
    label: str
    since: datetime
    current: bool


def _address(value: str) -> str:
    if not valid_address(value):
        raise ValueError("not the address of a push service")
    return value


def _label(value: str) -> str:
    label = value.strip()
    if not label or not label.isprintable():
        raise ValueError("label must be printable text")
    return label


class AddNotifiedDeviceOperation(BaseModel):
    """Typed request body for `add_notified_device`: the browser that asks. `endpoint` is what its
    push subscription gives; its keys are not sent, because a notice carries nothing to seal."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["add_notified_device"]
    endpoint: Annotated[str, Field(max_length=ADDRESS_MAX_CHARS), AfterValidator(_address)]
    label: Annotated[str, Field(max_length=LABEL_MAX_CHARS), AfterValidator(_label)]


class RemoveNotifiedDeviceOperation(BaseModel):
    """Typed request body for `remove_notified_device`: one of the asking person's devices."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["remove_notified_device"]
    subject: UUID


class NotifiedDeviceOperationItem(BaseModel):
    """One recorded change of the person's devices; `subject` is the device's id."""

    id: str
    kind: DeviceKind
    subject: str | None = None
    outcome: Literal["complete", "rejected"]
    reason: DeviceReason | None = None


def _key_item(key: NotificationKey) -> NotificationKeyItem:
    return NotificationKeyItem(id=key.id, public_key=key.public_key)


def _device_item(device: NotifiedDevice, session_id: str | None) -> NotifiedDeviceItem:
    return NotifiedDeviceItem(id=str(device.id), label=device.label, since=device.since,
                              current=device.session_id == session_id)


def _operation_item(done: DeviceAnswer) -> NotifiedDeviceOperationItem:
    return NotifiedDeviceOperationItem.model_validate({
        "id": str(done.id), "kind": done.kind,
        "subject": None if done.device is None else str(done.device),
        "outcome": done.outcome.value, "reason": done.reason,
    })


def _mapped(answer: Any, shape: Callable[[Any], BaseModel]) -> Any:
    return replace(answer, payload=None if answer.payload is None else shape(answer.payload))


def _mapped_page(read: Any, shape: Callable[[Any], BaseModel]) -> Any:
    return _mapped(read, lambda page: replace(page, items=tuple(shape(i) for i in page.items)))


def notification_routes(notifications: DeviceNotifications) -> tuple[CollectionRoute[Any], ...]:
    """Declare the two `management` collections: the key, and the caller's own devices."""

    async def _list_keys(_request: ReadRequest) -> Read[Page[NotificationKeyItem]]:
        return cast("Read[Page[NotificationKeyItem]]",
                    _mapped_page(notifications.keys(), _key_item))

    async def _get_key(request: ReadRequest) -> Read[NotificationKeyItem]:
        read = notifications.keys()
        found = next((key for key in read.payload.items if key.id == request.item_id), None) \
            if read.payload is not None else None
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
            payload=None if found is None else _key_item(found), observed_at=read.observed_at,
            source=read.source, scope=read.scope)

    async def _list_devices(request: ReadRequest) -> Read[Page[NotifiedDeviceItem]]:
        read = await notifications.list_devices(request.caller)
        return cast("Read[Page[NotifiedDeviceItem]]", _mapped_page(
            read, lambda device: _device_item(device, request.caller.session_id)))

    async def _get_device(request: ReadRequest) -> Read[NotifiedDeviceItem]:
        read = await notifications.device(request.caller, request.item_id or "")
        return cast("Read[NotifiedDeviceItem]", _mapped(
            read, lambda device: _device_item(device, request.caller.session_id)))

    return (
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="notification-keys",
            stable_name="notification_keys", item_type=NotificationKeyItem, callers=_PERSON,
            list_handler=_list_keys, item_handler=_get_key),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="notified-devices",
            stable_name="notified_devices", item_type=NotifiedDeviceItem, callers=_PERSON,
            list_handler=_list_devices, item_handler=_get_device),
    )


def notification_operations_route(
    notifications: DeviceNotifications, *, fresh_proof: FreshProofCheck,
) -> OperationRoute:
    """Declare the two kinds beside people's on `POST /v1/management/operations`. Removing only
    takes away, so it alone needs no fresh proof."""

    async def _submit(request: OperationRequest) -> OperationAnswer[NotifiedDeviceOperationItem]:
        body = request.payload
        if isinstance(body, AddNotifiedDeviceOperation):
            done = await notifications.add(
                request.caller, operation_id=body.id, address=body.endpoint, label=body.label)
        elif isinstance(body, RemoveNotifiedDeviceOperation):
            done = await notifications.remove(
                request.caller, operation_id=body.id, device=body.subject)
        else:
            raise TypeError("unexpected notified device operation payload")
        return cast("OperationAnswer[NotifiedDeviceOperationItem]", _mapped(done, _operation_item))

    async def _get(request: ReadRequest) -> Read[NotifiedDeviceOperationItem]:
        if request.item_id is None:
            raise ValueError("a notified device operation read needs its id")
        read = await notifications.operation(request.caller, request.item_id)
        return cast("Read[NotifiedDeviceOperationItem]", _mapped(read, _operation_item))

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="notified_device_operations",
        callers=_PERSON,
        kinds=(OperationKindSpec(ADD_DEVICE, AddNotifiedDeviceOperation, fresh_proof=True),
               OperationKindSpec(REMOVE_DEVICE, RemoveNotifiedDeviceOperation)),
        result_type=NotifiedDeviceOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof,
    )
