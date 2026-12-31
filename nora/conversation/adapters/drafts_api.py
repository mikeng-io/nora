"""Route declarations for `graph` `drafts` and the `intake` `approval` on Nora's v1 API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from nora.conversation.app.direct_transcript import TextScreen
from nora.conversation.app.drafts import (
    Approval,
    ApprovalRejection,
    Approvals,
    DraftReads,
    PrimaryRoom,
    RoomLabel,
    ShownDraft,
    ViewerAccess,
)
from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.drafts import DraftReason, Drafts, DraftState
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    PEOPLE,
    PEOPLE_AND_MCP,
    ByCaller,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.values import now_utc
from nora.web.v1 import (
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    RoomRef,
    open_to_mcp,
)

ApprovalOutcome = Literal["complete", "rejected"]


@open_to_mcp(
    "id", "text", "said_as", "room", "platform", "state", "reason", "made_at", "until",
    "approved_at", "settled_at")
class DraftItem(BaseModel):
    """Words Nora proposes to say in a room for the caller. The room hears `said_as: text`.
    `text` is null where Nora may not say it, `room` where the caller may not view the room."""

    id: str
    text: str | None
    said_as: str
    room: RoomRef | None
    #: The network of `room`, told and withheld with it.
    platform: str | None
    state: DraftState
    reason: DraftReason | None = None
    made_at: datetime
    #: Until when it waits for its approval.
    until: datetime
    approved_at: datetime | None = None
    settled_at: datetime | None = None
    #: The caller's own line of the portal room it was asked for in, by its `graph` `messages` id;
    #: null where it was asked for elsewhere.
    message: str | None = None


class ApproveDraftOperation(BaseModel):
    """Typed request body for `approval`: the caller tells Nora to say a draft of theirs, as it
    stands and once. A draft never changes, so its id names its exact words and room."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["approval"]
    subject: UUID


class ApprovalOperationItem(BaseModel):
    """One approval of the draft `subject`, or why it changed nothing. `state` is how the draft
    stands now, null where there is no such draft of the caller's."""

    id: str
    kind: Literal["approval"]
    subject: str
    outcome: ApprovalOutcome
    reason: ApprovalRejection | None = None
    state: DraftState | None = None
    recorded_at: datetime


def _to_item(shown: ShownDraft) -> DraftItem:
    draft = shown.draft
    return DraftItem(
        id=str(draft.id), text=shown.text, said_as=draft.said_as,
        room=None if shown.room is None else RoomRef(id=shown.room.id, name=shown.room.name),
        platform=None if shown.room is None else draft.room.platform,
        state=shown.state, reason=shown.reason, made_at=draft.made_at,
        until=draft.open_until, approved_at=draft.approved_at,
        settled_at=draft.settled_at,
        message=None if shown.line is None else str(shown.line))


def _to_approval(approval: Approval) -> ApprovalOperationItem:
    return ApprovalOperationItem(
        id=str(approval.id), kind="approval", subject=str(approval.draft_id),
        outcome="complete" if approval.reason is None else "rejected", reason=approval.reason,
        state=approval.state, recorded_at=approval.recorded_at)


def _person(caller: Any) -> str:
    if caller.person_id is None:
        raise ValueError("draft routes require a person caller")
    return str(caller.person_id)


def drafts_route(
    *, drafts: Drafts, access: DirectAccess, viewer_access: ViewerAccess, screen: TextScreen,
    room_label: RoomLabel | None = None, primary_room: PrimaryRoom | None = None,
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[DraftItem]:
    """Declare the `graph` `drafts` collection: the caller's own drafts, paged, and one by id."""
    readers = ByCaller(*(DraftReads(
        drafts=drafts, access=access, viewer_access=viewer_access, screen=screen,
        room_label=room_label, primary_room=primary_room, clock=clock, outside=outside)
        for outside in (False, True)))

    async def _list(request: ReadRequest) -> Read[Page[DraftItem]]:
        result = await readers(request.caller).list_drafts(
            _person(request.caller), cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT)
        if result.payload is None:
            return cast("Read[Page[DraftItem]]", result)
        page: Page[DraftItem] = replace(
            cast("Any", result.payload), items=tuple(map(_to_item, result.payload.items)))
        return replace(cast("Any", result), payload=page)

    async def _get(request: ReadRequest) -> Read[DraftItem]:
        if request.item_id is None:
            raise ValueError("get_draft requires item_id")
        result = await readers(request.caller).get_draft(
            _person(request.caller), ref=request.item_id)
        payload = _to_item(result.payload) if result.payload is not None else None
        mapped: Read[DraftItem] = replace(cast("Any", result), payload=payload)
        return mapped

    return CollectionRoute(
        contract=ContractName.GRAPH, collection="drafts", stable_name="drafts",
        summary="List the drafts Nora made for the caller to approve.",
        item_type=DraftItem, callers=PEOPLE_AND_MCP,
        list_handler=_list, item_handler=_get, paged=True,
        description="The caller's own drafts, newest first. `approved` is on its way; `sent`, "
                    "`lapsed`, `refused` and `uncertain` are how a draft ended.",
    )


def approval_operations_route(
    *, drafts: Drafts, access: DirectAccess, screen: TextScreen, sent: bool,
    clock: Callable[[], datetime] = now_utc,
) -> OperationRoute:
    """Declare `approval` on `POST /v1/intake/operations` and its read-back. `sent` says whether
    a running Nora sends approved drafts; until one does, every approval is unavailable."""
    approvals = Approvals(drafts=drafts, access=access, screen=screen, sent=sent, clock=clock)

    async def _submit(request: OperationRequest) -> OperationAnswer[ApprovalOperationItem]:
        body = request.payload
        if not isinstance(body, ApproveDraftOperation):
            raise TypeError("unexpected approval operation payload")
        answer = await approvals.take(
            actor=_person(request.caller), operation_id=body.id, draft_id=body.subject)
        payload = _to_approval(answer.payload) if answer.payload is not None else None
        mapped: OperationAnswer[ApprovalOperationItem] = replace(
            cast("Any", answer), payload=payload)
        return mapped

    async def _get(request: ReadRequest) -> Read[ApprovalOperationItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        read = await approvals.get(_person(request.caller), operation_id=request.item_id)
        payload = _to_approval(read.payload) if read.payload is not None else None
        mapped: Read[ApprovalOperationItem] = replace(cast("Any", read), payload=payload)
        return mapped

    return OperationRoute(
        contract=ContractName.INTAKE, stable_name="approval_operations",
        callers=PEOPLE,
        kinds=(OperationKindSpec("approval", ApproveDraftOperation),),
        result_type=ApprovalOperationItem, submit_handler=_submit, get_handler=_get,
    )
