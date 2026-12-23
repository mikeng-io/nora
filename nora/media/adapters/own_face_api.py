"""Route declaration for what a person says of their own face through the `intake` contract."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.media.adapters.marks_api import own_session
from nora.media.app.own_face import OwnFaces
from nora.media.domain.face_operations import (
    FaceOperationKind,
    FaceOperationOutcome,
    FaceOperationRecord,
    FaceRejection,
)
from nora.web.v1 import OperationKindSpec, OperationRoute

_SUBJECT = {"min_length": 1, "max_length": 128, "pattern": r"^[A-Za-z0-9_-]+$"}


class _FaceOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID


class NameOwnFaceOperation(_FaceOperation):
    """*That's me*: the caller says that a face in a picture is their own."""

    kind: Literal["name_own_face"]
    subject: Annotated[str, Field(description="The id of a mark that has a place.", **_SUBJECT)]


class RefuseNameOperation(_FaceOperation):
    """*Not me*: the caller's name goes from a picture for good. The answer never says whether
    anything named them there."""

    kind: Literal["refuse_name"]
    subject: Annotated[str, Field(description="The id of a picture or video.", **_SUBJECT)]


class RemoveReferenceOperation(_FaceOperation):
    """The caller removes one of their own references."""

    kind: Literal["remove_reference"]
    subject: Annotated[str, Field(description="The id of a reference.", **_SUBJECT)]


class FaceOperationItem(BaseModel):
    """One recorded saying: the caller's id, what it was about and what it came to."""

    id: str
    kind: FaceOperationKind
    subject: str
    outcome: FaceOperationOutcome
    reason: FaceRejection | None = None
    turned_off: bool = Field(False, description=(
        "Whether this removed the caller's last reference and so turned their recognition off."))
    recorded_at: datetime


def _item(record: FaceOperationRecord | None) -> FaceOperationItem | None:
    if record is None:
        return None
    asked = record.operation
    return FaceOperationItem(
        id=str(asked.id), kind=asked.kind, subject=asked.subject, outcome=record.outcome,
        reason=record.reason, turned_off=record.turned_off, recorded_at=record.recorded_at)


def own_face_operations_route(faces: OwnFaces) -> OperationRoute:
    """Media's kinds of `POST /v1/intake/operations`, for a person's own session only: a client
    sign-in is denied, and none needs a fresh proof."""
    async def _submit(request: OperationRequest) -> OperationAnswer[FaceOperationItem]:
        body = request.payload
        if not isinstance(
                body, (NameOwnFaceOperation, RefuseNameOperation, RemoveReferenceOperation)):
            raise TypeError("unexpected face operation payload")
        answer = await faces.apply(
            own_session(request.caller), operation_id=body.id, kind=body.kind,
            subject=body.subject)
        return cast("OperationAnswer[FaceOperationItem]",
                    replace(cast("Any", answer), payload=_item(answer.payload)))

    async def _get(request: ReadRequest) -> Read[FaceOperationItem]:
        if request.item_id is None:
            raise TypeError("get_operation requires an item id")
        read = await faces.recorded(own_session(request.caller), request.item_id)
        return cast("Read[FaceOperationItem]",
                    replace(cast("Any", read), payload=_item(read.payload)))

    return OperationRoute(
        contract=ContractName.INTAKE,
        stable_name="own_face_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(
            OperationKindSpec("name_own_face", NameOwnFaceOperation),
            OperationKindSpec("refuse_name", RefuseNameOperation),
            OperationKindSpec("remove_reference", RemoveReferenceOperation),
        ),
        result_type=FaceOperationItem,
        submit_handler=_submit,
        get_handler=_get,
    )
