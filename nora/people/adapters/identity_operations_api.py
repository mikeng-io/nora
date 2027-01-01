"""The `management` operations «register» and «suspend» as they cross."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.registry_rows import NOTE_LENGTH
from nora.people.app.identity_operations import (
    REGISTER,
    SUSPEND,
    RegisterAsked,
    SuspendAsked,
    SuspendOperations,
)
from nora.people.app.session_operations import ManagementOperation
from nora.web.v1 import OperationKindSpec, OperationRoute


def _trimmed(value: str) -> str:
    if value != value.strip():
        raise ValueError("has a blank at its ends")
    return value


_Named = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_trimmed)]


class RegisterOperation(BaseModel):
    """Makes one account seen in a room a new identity, the answer's `subject`, that nothing is
    allowed; needs `manage_members` there. `no_such_account`: it is not on the room's member list;
    `at_host`: the host's file holds the people. An `incomplete` one goes on when sent again."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["register"]
    platform: Literal["signal", "discord", "whatsapp", "instagram", "telegram"]
    native_id: Annotated[_Named, Field(description=(
        "The platform's own id of the account, any that the room's member list has of it."))]
    resource: Annotated[_Named, Field(description="The room, by its id in `resources`.")]


REGISTER_MODELS: tuple[tuple[str, type[BaseModel]], ...] = ((REGISTER, RegisterOperation),)


def register_asked(body: RegisterOperation) -> RegisterAsked:
    """The typed request behind one body."""
    return RegisterAsked(body.id, body.platform, body.native_id, body.resource)


class SuspendOperation(BaseModel):
    """Suspends an identity: every door, platform and app refuses them from the next question on.
    What they were given stands, and is in force again when the suspension ends."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["suspend"]
    subject: Annotated[_Named, Field(description="The person, by their identity id.")]
    why: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=NOTE_LENGTH,
        pattern=r"^[^\x00-\x1f\x7f]+$"), Field(description=(
            "Kept in the record of the operation, and told to nobody."))]


class SuspendOperationItem(BaseModel):
    """One recorded suspension. Refused as `no_such_subject` where nobody has that id, and as
    `at_host`, which is not recorded, where the host's file holds the people."""

    id: str
    kind: Literal["suspend"]
    subject: str
    outcome: Literal["complete", "rejected"]
    reason: Literal["operation_conflict", "no_such_subject", "at_host"] | None = None
    recorded_at: datetime | None = None


def _item(done: ManagementOperation) -> SuspendOperationItem:
    return SuspendOperationItem.model_validate({
        "id": str(done.id), "kind": done.kind, "subject": done.subject,
        "outcome": done.outcome.value, "reason": done.reason, "recorded_at": done.recorded_at})


def suspend_operations_route(suspensions: SuspendOperations) -> OperationRoute:
    """Declare `suspend` beside the operator's other changes on `POST /v1/management/operations`.
    It is the operator's alone, so the public door refuses to be built with it."""

    async def _submit(request: OperationRequest) -> OperationAnswer[SuspendOperationItem]:
        body = request.payload
        if not isinstance(body, SuspendOperation):
            raise TypeError("unexpected suspension payload")
        done = await suspensions.submit(
            request.caller, SuspendAsked(body.id, body.subject, body.why))
        return _shaped(done)

    async def _get(request: ReadRequest) -> Read[SuspendOperationItem]:
        return _shaped(await suspensions.get(
            request.caller, operation_id=request.item_id or ""))

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="suspend_operations",
        callers=frozenset({CallerKind.OPERATOR}),
        kinds=(OperationKindSpec(SUSPEND, SuspendOperation),),
        result_type=SuspendOperationItem, submit_handler=_submit, get_handler=_get)


def _shaped(told: Any) -> Any:
    return replace(told, payload=None if told.payload is None else _item(told.payload))
