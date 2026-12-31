"""Route declaration for the `intake` contract's `dispute`, `forget` and `stop`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from nora.domain.api import (
    MAX_CURSOR_LENGTH,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.memory.adapters.api import UNIT_MAX_LENGTH, ClaimListParams
from nora.memory.app.intake import ClaimOperations
from nora.memory.app.member_reads import MemberGraph
from nora.memory.app.stops import ThreadStops
from nora.memory.app.subject_claims import DEFAULT_READ_TIMEOUT_SECONDS, ViewerAccess
from nora.memory.domain.operations import (
    ClaimActing,
    MemoryOperationOutcome,
    MemoryOperationRecord,
    MemoryOperations,
    PersonOperationKind,
    PersonRejectionReason,
    ThreadStopping,
)
from nora.web.v1 import FreshProofCheck, OperationKindSpec, OperationRoute

SUBJECT_MAX_LENGTH = 128


def _now_utc() -> datetime:
    return datetime.now(UTC)


class _ClaimOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    unit: Annotated[str, Field(min_length=1, max_length=UNIT_MAX_LENGTH)]
    subject: Annotated[str, Field(min_length=1, max_length=SUBJECT_MAX_LENGTH)]

    @field_validator("unit")
    @classmethod
    def _valid_unit(cls, value: str) -> str:
        return ClaimListParams(unit=value).unit

    @field_validator("subject")
    @classmethod
    def _valid_subject(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or "\x00" in value:
            raise ValueError("subject must be a trimmed non-blank claim id")
        return value


class DisputeClaimOperation(_ClaimOperation):
    """Typed request body for `dispute`: a claim about the actor is wrong."""

    kind: Literal["dispute"]


class ForgetClaimOperation(_ClaimOperation):
    """Typed request body for `forget`: take a claim about the actor away."""

    kind: Literal["forget"]


class StopThreadOperation(BaseModel):
    """Typed request body for `stop`: end what a thread is about, owed to the actor alone or an
    alert about what they do. `subject` is the thread's id."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["stop"]
    unit: Annotated[str, Field(min_length=1, max_length=UNIT_MAX_LENGTH)]
    subject: Annotated[str, Field(min_length=1, max_length=MAX_CURSOR_LENGTH)]


class IntakeOperationItem(BaseModel):
    """One recorded dispute, forget or stop: echoed ids, its outcome and why it applied nothing."""

    id: str
    kind: PersonOperationKind
    unit: str
    subject: str
    outcome: MemoryOperationOutcome
    reason: PersonRejectionReason | None = None
    recorded_at: datetime


def _to_item(record: MemoryOperationRecord) -> IntakeOperationItem:
    return IntakeOperationItem(
        id=str(record.id), kind=cast("PersonOperationKind", record.kind), unit=record.unit,
        subject=record.subject, outcome=record.outcome,
        reason=cast("PersonRejectionReason | None", record.reason), recorded_at=record.recorded_at,
    )


def _person(caller: Any) -> str:
    if caller.person_id is None:
        raise ValueError("intake operation route requires a person caller")
    return str(caller.person_id)


def intake_operations_route(
    *,
    store: MemoryOperations,
    claims: ClaimActing,
    viewer_access: ViewerAccess,
    fresh_proof: FreshProofCheck,
    stopping: ThreadStopping,
    graph: MemberGraph,
    bindings: BindingStore,
    clock: Callable[[], datetime] = _now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> OperationRoute:
    """Declare `POST /v1/intake/operations` and `GET /v1/intake/operations/{id}`. A `forget`
    needs a fresh proof (`fresh_proof`, people's check); a `dispute` and a `stop` do not."""
    ops = ClaimOperations(
        store=store, claims=claims, viewer_access=viewer_access, clock=clock,
        read_timeout=read_timeout,
    )
    stops = ThreadStops(
        store=store, stopping=stopping, graph=graph, bindings=bindings,
        viewer_access=viewer_access, clock=clock, read_timeout=read_timeout,
    )

    async def _submit(request: OperationRequest) -> OperationAnswer[IntakeOperationItem]:
        body = request.payload
        actor = _person(request.caller)
        if isinstance(body, StopThreadOperation):
            answer = await stops.stop(
                actor=actor, operation_id=body.id, unit=body.unit, thread=body.subject,
            )
        elif isinstance(body, (DisputeClaimOperation, ForgetClaimOperation)):
            answer = await ops.apply(
                actor=actor, operation_id=body.id, kind=body.kind, unit=body.unit,
                subject=body.subject,
            )
        else:
            raise TypeError("unexpected intake operation payload")
        payload = _to_item(answer.payload) if answer.payload is not None else None
        mapped: OperationAnswer[IntakeOperationItem] = replace(cast("Any", answer), payload=payload)
        return mapped

    async def _get(request: ReadRequest) -> Read[IntakeOperationItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        read = await ops.get_operation(_person(request.caller), operation_id=request.item_id)
        payload = _to_item(read.payload) if read.payload is not None else None
        mapped: Read[IntakeOperationItem] = replace(cast("Any", read), payload=payload)
        return mapped

    return OperationRoute(
        contract=ContractName.INTAKE,
        stable_name="intake_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(
            OperationKindSpec("dispute", DisputeClaimOperation),
            OperationKindSpec("forget", ForgetClaimOperation, fresh_proof=True),
            OperationKindSpec("stop", StopThreadOperation),
        ),
        result_type=IntakeOperationItem,
        submit_handler=_submit,
        get_handler=_get,
        fresh_proof=fresh_proof,
    )
