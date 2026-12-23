"""Route declaration for the `intake` `pick` on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.conversation.app.picks import PickAnswer, PickOperations, SeeOffer
from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.picks import PickRejection, Picks
from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.web.v1 import OperationKindSpec, OperationRoute


def _now_utc() -> datetime:
    return datetime.now(UTC)


SUBJECT_MAX_LENGTH = 128


class PickOptionOperation(BaseModel):
    """Typed request body for `pick`: the caller chooses `option` of the offer `subject`. A later
    pick takes the place of an earlier one while the offer is open."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["pick"]
    subject: Annotated[str, Field(min_length=1, max_length=SUBJECT_MAX_LENGTH)]
    option: Annotated[str, Field(min_length=1, max_length=64)]


class PickOperationItem(BaseModel):
    """One pick of the offer `subject`, or why it changed nothing."""

    id: str
    kind: Literal["pick"]
    subject: str
    option: str
    outcome: Literal["complete", "rejected"]
    reason: PickRejection | None = None
    recorded_at: datetime


def _to_item(pick: PickAnswer) -> PickOperationItem:
    return PickOperationItem(
        id=str(pick.id), kind="pick", subject=pick.offer_id, option=pick.option,
        outcome="complete" if pick.reason is None else "rejected", reason=pick.reason,
        recorded_at=pick.recorded_at)


def _person(caller: Any) -> str:
    if caller.person_id is None:
        raise ValueError("pick operation route requires a person caller")
    return str(caller.person_id)


def pick_operations_route(
    *, picks: Picks, see: SeeOffer, access: DirectAccess, taken: bool,
    clock: Callable[[], datetime] = _now_utc,
) -> OperationRoute:
    """Declare `pick` on `POST /v1/intake/operations` and its read-back. `see` answers whether
    the actor may see the offer's matter, `taken` whether a running Nora acts on picks."""
    operations = PickOperations(
        picks=picks, see=see, access=access, taken=taken, clock=clock)

    async def _submit(request: OperationRequest) -> OperationAnswer[PickOperationItem]:
        body = request.payload
        if not isinstance(body, PickOptionOperation):
            raise TypeError("unexpected pick operation payload")
        answer = await operations.take(
            actor=_person(request.caller), operation_id=body.id, offer_id=body.subject,
            option=body.option)
        payload = _to_item(answer.payload) if answer.payload is not None else None
        mapped: OperationAnswer[PickOperationItem] = replace(cast("Any", answer), payload=payload)
        return mapped

    async def _get(request: ReadRequest) -> Read[PickOperationItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        read = await operations.get(_person(request.caller), operation_id=request.item_id)
        payload = _to_item(read.payload) if read.payload is not None else None
        mapped: Read[PickOperationItem] = replace(cast("Any", read), payload=payload)
        return mapped

    return OperationRoute(
        contract=ContractName.INTAKE, stable_name="pick_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(OperationKindSpec("pick", PickOptionOperation),), result_type=PickOperationItem,
        submit_handler=_submit, get_handler=_get)
