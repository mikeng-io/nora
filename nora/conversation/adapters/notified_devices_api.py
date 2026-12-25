"""The `management` `notified-devices` collection on Nora's API, and the operations that add
this browser, renew its address and remove a device."""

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
)
from nora.conversation.domain.notified_devices import (
    ADD_DEVICE,
    ADDRESS_MAX_CHARS,
    LABEL_MAX_CHARS,
    REMOVE_DEVICE,
    RENEW_DEVICE,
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
    ReadRequest,
)
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

_PERSON = frozenset({CallerKind.PERSON})


class NotifiedDeviceItem(BaseModel):
    """One of the asking person's browsers that is told when Nora writes to the portal and
    nobody looks at it, while its `session` lives. `current` is the one that asks."""

    id: str
    label: str
    session: str
    added_at: datetime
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


class RenewNotifiedDeviceOperation(BaseModel):
    """Typed request body for `renew_notified_device`: the `endpoint` a browser was given in place
    of its last one, for the device of the very session that asks."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["renew_notified_device"]
    subject: UUID
    endpoint: Annotated[str, Field(max_length=ADDRESS_MAX_CHARS), AfterValidator(_address)]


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
    recorded_at: datetime


def _device_item(device: NotifiedDevice, session_id: str | None) -> NotifiedDeviceItem:
    return NotifiedDeviceItem(id=str(device.id), label=device.label, session=device.session_id,
                              added_at=device.added_at, current=device.session_id == session_id)


def _operation_item(done: DeviceAnswer) -> NotifiedDeviceOperationItem:
    return NotifiedDeviceOperationItem.model_validate({
        "id": str(done.id), "kind": done.kind,
        "subject": None if done.device is None else str(done.device),
        "outcome": done.outcome.value, "reason": done.reason, "recorded_at": done.recorded_at,
    })


def _mapped(answer: Any, shape: Callable[[Any], BaseModel]) -> Any:
    return replace(answer, payload=None if answer.payload is None else shape(answer.payload))


def notified_devices_route(
    notifications: DeviceNotifications,
) -> CollectionRoute[NotifiedDeviceItem]:
    """Declare the `management` `notified-devices` collection: the caller's own."""

    async def _list_devices(request: ReadRequest) -> Read[Page[NotifiedDeviceItem]]:
        read = await notifications.list_devices(request.caller)
        if read.payload is None:
            return cast("Read[Page[NotifiedDeviceItem]]", read)
        items = tuple(_device_item(d, request.caller.session_id) for d in read.payload.items)
        page: Page[NotifiedDeviceItem] = replace(cast("Any", read.payload), items=items)
        return replace(cast("Any", read), payload=page)

    async def _get_device(request: ReadRequest) -> Read[NotifiedDeviceItem]:
        read = await notifications.device(request.caller, request.item_id or "")
        return cast("Read[NotifiedDeviceItem]", _mapped(
            read, lambda device: _device_item(device, request.caller.session_id)))

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="notified-devices",
        stable_name="notified_devices", item_type=NotifiedDeviceItem, callers=_PERSON,
        summary="List the caller's devices that are told when Nora wrote.",
        list_handler=_list_devices, item_handler=_get_device)


def notified_device_operations_route(
    notifications: DeviceNotifications, *, fresh_proof: FreshProofCheck,
) -> OperationRoute:
    """Declare the kinds beside people's on `POST /v1/management/operations`. Only adding needs
    fresh proof: removing takes away, and renewing gives a session no more than it was given."""

    async def _submit(request: OperationRequest) -> OperationAnswer[NotifiedDeviceOperationItem]:
        body = request.payload
        if isinstance(body, AddNotifiedDeviceOperation):
            done = await notifications.add(
                request.caller, operation_id=body.id, address=body.endpoint, label=body.label)
        elif isinstance(body, RenewNotifiedDeviceOperation):
            done = await notifications.renew(
                request.caller, operation_id=body.id, device=body.subject, address=body.endpoint)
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
               OperationKindSpec(RENEW_DEVICE, RenewNotifiedDeviceOperation),
               OperationKindSpec(REMOVE_DEVICE, RemoveNotifiedDeviceOperation)),
        result_type=NotifiedDeviceOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof,
    )
