"""Route declaration for the `management` operations on Nora's API: «end a session», turning
recognition off or on, and linking and unlinking the caller's own accounts.

Every `management` kind a person makes needs fresh proof, except ending their own session and
turning their own recognition off: those only take away, so a borrowed device gains nothing."""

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
from nora.people.app.fresh_proof import FreshProof
from nora.people.app.portal_links import (
    APPROVE_LINK,
    CHOOSE_SURVIVOR,
    LINK_CODE,
    LINK_KINDS,
    REFUSE_LINK,
    UNLINK,
    LinkCommand,
    PortalLinks,
)
from nora.people.app.recognition import (
    RECOGNITION_KINDS,
    TURN_OFF_RECOGNITION,
    TURN_ON_RECOGNITION,
    RecognitionOperations,
)
from nora.people.app.session_operations import (
    END_SESSION,
    LINK,
    LinkStanding,
    ManagementOperation,
    ManagementRejection,
    SessionOperations,
)
from nora.people.app.session_operations import answer as unwired
from nora.people.domain.links import LinkRole
from nora.people.domain.sessions import SessionAuthority
from nora.web.v1 import OperationKindSpec, OperationRoute

ManagementOperationOutcome = Literal[
    "complete", "rejected", "incomplete", "unavailable", "uncertain"]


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


class _OwnAccount(BaseModel):
    """An operation on one of the asking person's own accounts, by its id in `accounts`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: Annotated[str, Field(min_length=1, max_length=128)]


class LinkCodeOperation(_OwnAccount):
    """Typed request body for `link_code`: a code for `subject`, to bring from the
    other account. Sent again, it answers the same code while that can still be brought."""

    kind: Literal["link_code"]


class LinkOperation(_OwnAccount):
    """Typed request body for `link`: opens a link request between `subject` and
    the account the code was made for. It approves nothing."""

    kind: Literal["link"]
    code: Annotated[str, Field(min_length=1, max_length=64, repr=False)]


class UnlinkOperation(_OwnAccount):
    """Typed request body for `unlink`. Every session of the person ends with it."""

    kind: Literal["unlink"]


class _SeenLink(BaseModel):
    """An operation on one open request, naming the `revision` the person was shown: what
    changed since is rejected as `stale_revision`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: Annotated[str, Field(min_length=1, max_length=128)]
    revision: Annotated[str, Field(min_length=1, max_length=128)]


class ApproveLinkOperation(_SeenLink):
    """Typed request body for `approve_link`: the asking person's own side."""

    kind: Literal["approve_link"]


class RefuseLinkOperation(_SeenLink):
    """Typed request body for `refuse_link`: ends the request, from either side."""

    kind: Literal["refuse_link"]


class ChooseSurvivorOperation(_SeenLink):
    """Typed request body for `choose_survivor`: the side whose identity stays. A change
    voids both approvals."""

    kind: Literal["choose_survivor"]
    survivor: LinkRole


ManagementKind = Literal[
    "end_session", "turn_off_recognition", "turn_on_recognition", "link_code", "link",
    "approve_link", "refuse_link", "choose_survivor", "unlink",
]


class ManagementOperationItem(BaseModel):
    """One recorded `management` operation: echoed ids, kind, outcome and reason only. A
    recognition choice has no subject."""

    id: str
    kind: ManagementKind
    subject: str | None = None
    outcome: ManagementOperationOutcome
    reason: ManagementRejection | None = None
    link: Annotated[str | None, Field(
        description="`link`: the request it opened, by its id in `links`.")] = None
    state: Annotated[LinkStanding | None, Field(
        description="`approve_link`: `waiting` for the other side, or `linked`.")] = None
    code: Annotated[str | None, Field(repr=False, description=(
        "`link_code`: the code, also when the operation is sent again. None once it lapsed or "
        "was used, and none when the operation is read back."))] = None
    until: Annotated[datetime | None, Field(
        description="When `code` lapses; with the code only.")] = None


def _to_item(record: ManagementOperation) -> ManagementOperationItem:
    return ManagementOperationItem.model_validate({
        "id": str(record.id),
        "kind": record.kind,
        "subject": record.subject,
        "outcome": record.outcome.value,
        "reason": record.reason,
        "link": record.link,
        "state": record.state,
        "code": record.code,
        "until": record.until,
    })


def _command(body: BaseModel) -> LinkCommand | None:
    """The one link command a request body names, or None for a body of another subject."""
    if not isinstance(body, (_OwnAccount, _SeenLink)):
        return None
    return LinkCommand(**body.model_dump(exclude={"id"}))


def _now_utc() -> datetime:
    return datetime.now(UTC)


# Exemption from fresh proof is the explicit act: every other kind here needs it.
_NO_FRESH_PROOF = frozenset({END_SESSION, TURN_OFF_RECOGNITION})
_KINDS: tuple[tuple[str, type[BaseModel]], ...] = (
    (END_SESSION, EndSessionOperation),
    (TURN_OFF_RECOGNITION, TurnOffRecognitionOperation),
    (TURN_ON_RECOGNITION, TurnOnRecognitionOperation),
    (LINK_CODE, LinkCodeOperation),
    (LINK, LinkOperation),
    (APPROVE_LINK, ApproveLinkOperation),
    (REFUSE_LINK, RefuseLinkOperation),
    (CHOOSE_SURVIVOR, ChooseSurvivorOperation),
    (UNLINK, UnlinkOperation),
)
_ALL_KINDS = frozenset({END_SESSION}) | RECOGNITION_KINDS | LINK_KINDS


def management_operations_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    fresh_proof_window: timedelta,
    recognition: RecognitionOperations | None = None,
    links: PortalLinks | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> OperationRoute:
    """Declare `POST /v1/management/operations` and `GET /v1/management/operations/{id}`.
    Without `recognition` or `links` their kinds answer unavailable."""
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
        elif (command := _command(body)) is not None:
            if links is None:
                answer = unwired(OperationOutcome.UNAVAILABLE, None, clock())
            else:
                answer = await links.submit(request.caller, operation_id=body.id, command=command)
        else:
            raise TypeError("unexpected management operation payload")
        payload = _to_item(answer.payload) if answer.payload is not None else None
        return cast("OperationAnswer[ManagementOperationItem]",
                    replace(cast("Any", answer), payload=payload))

    async def _get(request: ReadRequest) -> Read[ManagementOperationItem]:
        if request.item_id is None:
            raise ValueError("a management operation read needs its id")
        read = await ops.get(request.caller, operation_id=request.item_id, kinds=_ALL_KINDS)
        if links is not None:
            read = await links.settled_read(request.caller, read)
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
