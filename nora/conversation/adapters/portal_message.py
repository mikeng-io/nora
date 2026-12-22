"""The `intake` `message` operation on Nora's v1 API, and the portal room's lines in Postgres:
found by their operation, written in one transaction with the turn they are owed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.conversation.app.portal_message import PortalMessages
from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.portal_message import (
    MESSAGE_MAX_CHARS,
    PortalLine,
    PortalMessageRecord,
)
from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.models import EditTarget, NormalizedMessage
from nora.web.v1 import OperationKindSpec, OperationRoute

#: Room for `MESSAGE_MAX_CHARS` four-byte characters and the rest of the body.
MESSAGE_BODY_BYTES = 24_576

#: Writes the owed turn in the line's transaction: `(conn, message, row_id)`.
OweTurn = Callable[[AsyncConnection, NormalizedMessage, int], Awaitable[None]]


class SendMessageOperation(BaseModel):
    """Typed request body for `message`: what the signed-in person says to Nora. The room, the
    sender and the time are Nora's to stamp, never the request's."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["message"]
    text: str

    @field_validator("text")
    @classmethod
    def _valid_text(cls, value: str) -> str:
        text = value.strip()
        if not text or len(text) > MESSAGE_MAX_CHARS or "\x00" in text:
            raise ValueError(f"text must be 1 to {MESSAGE_MAX_CHARS} characters once trimmed")
        return text


class MessageOperationItem(BaseModel):
    """One recorded message: its operation, and the line `GET /v1/graph/messages` shows."""

    id: str
    kind: Literal["message"]
    message_id: str
    recorded_at: datetime


def _to_item(record: PortalMessageRecord) -> MessageOperationItem:
    return MessageOperationItem(id=str(record.id), kind="message", message_id=record.message_id,
                                recorded_at=record.recorded_at)


def _person(caller: Any) -> str:
    if caller.person_id is None:
        raise ValueError("message operation route requires a person caller")
    return str(caller.person_id)


class SqlPortalLines:
    """`PortalLines` on the record: a line is found by its operation as an edit finds its
    target, and written through `SqlRecordStore.append` with its turn in the append's own
    transaction, so neither is written without the other, nor a line its sender cannot read."""

    def __init__(self, *, records: Any, owe_turn: OweTurn) -> None:
        self._records = records
        self._owe_turn = owe_turn

    async def find(self, owners: frozenset[str], operation_id: UUID) -> PortalLine | None:
        handle = EditTarget(message_id=str(operation_id))
        for owner in sorted(owners):
            found = await self._records.find_edited(
                conversation_id=owner, target=handle, sender_id=owner)
            # The lookup asks no platform; only a portal room's holder sends from its own id.
            if found is not None and not found.is_nora and found.sender_id == owner:
                return PortalLine(message_id=found.id, body=found.first_body,
                                  recorded_at=datetime.fromtimestamp(found.ts / 1000, tz=UTC))
        return None

    async def record(self, message: NormalizedMessage, *, person_id: str) -> int:
        async def _turn(conn: AsyncConnection, row_id: int) -> None:
            await self._owe_turn(conn, message, row_id)

        row_id: int = await self._records.append(
            message=message, person_id=person_id, tx_hook=_turn, owner_required=True)
        return row_id


def message_operations_route(
    *,
    lines: Any,
    access: DirectAccess,
    primary_unit: Callable[[], str | None],
    answered: bool,
) -> OperationRoute:
    """Declare `message` on `POST /v1/intake/operations` and its read-back, beside memory's
    kinds. `answered` says whether a runner answers portal turns; until one does, every
    message is unavailable."""
    messages = PortalMessages(lines=lines, access=access, primary_unit=primary_unit,
                              answered=answered)

    async def _submit(request: OperationRequest) -> OperationAnswer[MessageOperationItem]:
        body = request.payload
        if not isinstance(body, SendMessageOperation):
            raise TypeError("unexpected message operation payload")
        answer = await messages.take(
            actor=_person(request.caller), operation_id=body.id, text=body.text)
        payload = _to_item(answer.payload) if answer.payload is not None else None
        return OperationAnswer(
            outcome=answer.outcome, payload=payload, observed_at=answer.observed_at,
            source=answer.source, scope=answer.scope, failed_sources=answer.failed_sources,
            complete=answer.complete,
        )

    async def _get(request: ReadRequest) -> Read[MessageOperationItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        read = await messages.get(_person(request.caller), operation_id=request.item_id)
        return Read(
            outcome=read.outcome, payload=_to_item(read.payload) if read.payload else None,
            observed_at=read.observed_at, source=read.source, scope=read.scope,
            failed_sources=read.failed_sources, complete=read.complete,
        )

    return OperationRoute(
        contract=ContractName.INTAKE,
        stable_name="message_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(OperationKindSpec("message", SendMessageOperation),),
        result_type=MessageOperationItem,
        submit_handler=_submit,
        get_handler=_get,
        max_body_bytes=MESSAGE_BODY_BYTES,
    )
