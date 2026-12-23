"""Route declaration for the `management` operations on Nora's API: «end a session», turning
recognition off or on, and one's own «profile».

Every `management` kind a person makes needs fresh proof, except ending their own session and
turning their own recognition off, which only take away, and their own look, which gives nothing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.people.adapters.management_api import LookItem
from nora.people.app.fresh_proof import FreshProof
from nora.people.app.own_look import PROFILE, LookOperations
from nora.people.app.recognition import (
    RECOGNITION_KINDS,
    TURN_OFF_RECOGNITION,
    TURN_ON_RECOGNITION,
    RecognitionOperations,
)
from nora.people.app.session_operations import (
    END_SESSION,
    ManagementOperation,
    ManagementRejection,
    SessionOperations,
)
from nora.people.app.session_operations import answer as unwired
from nora.people.domain.people_in_reach import Look
from nora.people.domain.sessions import SessionAuthority
from nora.web.v1 import OperationKindSpec, OperationRoute

ManagementOperationOutcome = Literal["complete", "rejected", "unavailable", "uncertain"]


class EndSessionOperation(BaseModel):
    """Typed request body for `end_session`: the subject is one of the asking person's
    session ids, the one they are using included."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["end_session"]
    subject: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class _OwnRecognition(BaseModel):
    """A recognition choice names no subject: it is always the asking person's own."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID


class TurnOffRecognitionOperation(_OwnRecognition):
    """Typed request body for `turn_off_recognition`."""

    kind: Literal["turn_off_recognition"]


class TurnOnRecognitionOperation(_OwnRecognition):
    """Typed request body for `turn_on_recognition`."""

    kind: Literal["turn_on_recognition"]


class ProfileOperation(BaseModel):
    """Typed request body for `profile`: how the asking person is drawn, always their own. The
    look given is the whole of it, so what is null is left open again."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["profile"]
    look: LookItem


ManagementKind = Literal["end_session", "turn_off_recognition", "turn_on_recognition", "profile"]


class ManagementOperationItem(BaseModel):
    """One recorded `management` operation: echoed ids, kind, outcome and reason only. A
    recognition choice and a profile have no subject."""

    id: str
    kind: ManagementKind
    subject: str | None = None
    outcome: ManagementOperationOutcome
    reason: ManagementRejection | None = None


def _to_item(record: ManagementOperation) -> ManagementOperationItem:
    return ManagementOperationItem.model_validate({
        "id": str(record.id),
        "kind": record.kind,
        "subject": record.subject,
        "outcome": record.outcome.value,
        "reason": record.reason,
    })


def _now_utc() -> datetime:
    return datetime.now(UTC)


# Exemption from fresh proof is the explicit act: every other kind here needs it.
_NO_FRESH_PROOF = frozenset({END_SESSION, TURN_OFF_RECOGNITION, PROFILE})
_KINDS: tuple[tuple[str, type[BaseModel]], ...] = (
    (END_SESSION, EndSessionOperation),
    (TURN_OFF_RECOGNITION, TurnOffRecognitionOperation),
    (TURN_ON_RECOGNITION, TurnOnRecognitionOperation),
    (PROFILE, ProfileOperation),
)
_ALL_KINDS = frozenset({END_SESSION, PROFILE}) | RECOGNITION_KINDS


def management_operations_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    fresh_proof_window: timedelta,
    recognition: RecognitionOperations | None = None,
    looks: LookOperations | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> OperationRoute:
    """Declare `POST /v1/management/operations` and `GET /v1/management/operations/{id}`.
    Without `recognition` its two kinds answer unavailable, and `profile` without `looks`."""
    ops = SessionOperations(bindings=bindings, sessions=sessions, clock=clock)
    fresh_proof = FreshProof(
        bindings=bindings, sessions=sessions, window=fresh_proof_window, clock=clock,
    )

    async def _submit(request: OperationRequest) -> OperationAnswer[ManagementOperationItem]:
        body = request.payload
        if isinstance(body, EndSessionOperation):
            answer = await ops.end(request.caller, operation_id=body.id, session_id=body.subject)
        elif isinstance(body, (TurnOffRecognitionOperation, TurnOnRecognitionOperation)):
            if recognition is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await recognition.submit(
                    request.caller, kind=body.kind, operation_id=body.id)
        elif isinstance(body, ProfileOperation):
            if looks is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await looks.submit(
                    request.caller, operation_id=body.id, look=Look(**body.look.model_dump()))
        else:
            raise TypeError("unexpected management operation payload")
        payload = _to_item(answer.payload) if answer.payload is not None else None
        return cast("OperationAnswer[ManagementOperationItem]",
                    replace(cast("Any", answer), payload=payload))

    async def _get(request: ReadRequest) -> Read[ManagementOperationItem]:
        if request.item_id is None:
            raise ValueError("a management operation read needs its id")
        read = await ops.get(request.caller, operation_id=request.item_id, kinds=_ALL_KINDS)
        payload = _to_item(read.payload) if read.payload is not None else None
        return cast("Read[ManagementOperationItem]", replace(cast("Any", read), payload=payload))

    return OperationRoute(
        contract=ContractName.MANAGEMENT,
        stable_name="management_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=tuple(
            OperationKindSpec(kind, model, fresh_proof=kind not in _NO_FRESH_PROOF)
            for kind, model in _KINDS
        ),
        result_type=ManagementOperationItem,
        submit_handler=_submit,
        get_handler=_get,
        fresh_proof=fresh_proof.missing_step,
    )
