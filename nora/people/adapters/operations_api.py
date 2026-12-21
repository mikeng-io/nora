"""Route declaration for the `management` operations on Nora's API: «end a session».

Every `management` kind a person makes needs fresh proof, except ending their own session:
that only takes access away, so a borrowed device gains nothing by it."""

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
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.fresh_proof import FreshProof
from nora.people.app.session_operations import (
    END_SESSION,
    ManagementOperation,
    ManagementRejection,
    SessionOperations,
)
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


class ManagementOperationItem(BaseModel):
    """One recorded `management` operation: echoed ids, kind, outcome and reason only."""

    id: str
    kind: Literal["end_session"]
    subject: str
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
_NO_FRESH_PROOF = frozenset({END_SESSION})
_KINDS: tuple[tuple[str, type[BaseModel]], ...] = ((END_SESSION, EndSessionOperation),)


def management_operations_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    fresh_proof_window: timedelta,
    clock: Callable[[], datetime] = _now_utc,
) -> OperationRoute:
    """Declare `POST /v1/management/operations` and `GET /v1/management/operations/{id}`."""
    ops = SessionOperations(bindings=bindings, sessions=sessions, clock=clock)
    fresh_proof = FreshProof(
        bindings=bindings, sessions=sessions, window=fresh_proof_window, clock=clock,
    )

    async def _submit(request: OperationRequest) -> OperationAnswer[ManagementOperationItem]:
        body = request.payload
        if not isinstance(body, EndSessionOperation) or body.kind != END_SESSION:
            raise TypeError("unexpected management operation payload")
        answer = await ops.end(request.caller, operation_id=body.id, session_id=body.subject)
        payload = _to_item(answer.payload) if answer.payload is not None else None
        return cast("OperationAnswer[ManagementOperationItem]",
                    replace(cast("Any", answer), payload=payload))

    async def _get(request: ReadRequest) -> Read[ManagementOperationItem]:
        if request.item_id is None:
            raise ValueError("a management operation read needs its id")
        read = await ops.get(request.caller, operation_id=request.item_id)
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
