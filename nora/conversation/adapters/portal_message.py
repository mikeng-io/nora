"""The `intake` `message` operation on Nora's v1 API, and the portal room's lines in Postgres:
found by their operation, written in one transaction with the turn they are owed."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.conversation.app.direct_transcript import TextScreen
from nora.conversation.app.portal_message import PortalMessages
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.conversation.domain.portal_message import (
    MESSAGE_MAX_CHARS,
    PortalLine,
    PortalMessageRecord,
    read_envelope,
)
from nora.domain.api import (
    MAX_CURSOR_LENGTH,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.asked_about import AboutKind, AboutReference
from nora.domain.lineage import PORTAL
from nora.domain.models import EditTarget, NormalizedMessage
from nora.web.v1 import OperationKindSpec, OperationRoute

#: Room for a text and a picked part of `MESSAGE_MAX_CHARS` four-byte characters each, and the
#: rest of the body.
MESSAGE_BODY_BYTES = 40_960

#: The longest id a message may be asked about: a thread's address is a token like a cursor.
ABOUT_ID_MAX = MAX_CURSOR_LENGTH

#: Writes the owed turn in the line's transaction: `(conn, message, row_id)`.
OweTurn = Callable[[AsyncConnection, NormalizedMessage, int], Awaitable[None]]


class ReplyTo(BaseModel):
    """The line of hers a message answers, by the id `GET /v1/graph/messages` gives it, and the
    part of it that was picked, kept as sent: never trimmed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    message_id: str = Field(max_length=20)
    part: str | None = Field(default=None, min_length=1, max_length=MESSAGE_MAX_CHARS)

    @field_validator("part")
    @classmethod
    def _valid_part(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("part must not be blank or hold a NUL")
        return value


class About(BaseModel):
    """What the person had open when they wrote, by the id the API gives it: a thread's address, a
    holding's id, a person's, a place's or a document's. It is checked for its shape alone; Nora
    resolves it when she takes the message up, under what the person may see."""

    model_config = ConfigDict(extra="forbid", strict=True)

    kind: AboutKind
    id: str = Field(min_length=1, max_length=ABOUT_ID_MAX)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not value.isprintable() or value != value.strip():
            raise ValueError("id must be printable, with no space around it")
        return value


class SendMessageOperation(BaseModel):
    """Typed request body for `message`: what the signed-in person says to Nora. The room, the
    sender and the time are Nora's to stamp, never the request's."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["message"]
    text: str
    reply_to: ReplyTo | None = None
    about: About | None = None

    @field_validator("text")
    @classmethod
    def _valid_text(cls, value: str) -> str:
        text = value.strip()
        if not text or len(text) > MESSAGE_MAX_CHARS or "\x00" in text:
            raise ValueError(f"text must be 1 to {MESSAGE_MAX_CHARS} characters once trimmed")
        return text


class MessageOperationItem(BaseModel):
    """One recorded message: its operation, and as `subject` the line
    `GET /v1/graph/messages` shows."""

    id: str
    kind: Literal["message"]
    subject: str
    outcome: Literal["complete"]
    recorded_at: datetime


def _to_item(record: PortalMessageRecord) -> MessageOperationItem:
    return MessageOperationItem(id=str(record.id), kind="message", subject=record.message_id,
                                outcome="complete", recorded_at=record.recorded_at)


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
                rows, _ = await self._records.by_ids(
                    platform=PORTAL, conversation_id=owner, ids=(found.id,))
                held = rows.get(found.id)
                return PortalLine(message_id=found.id, body=found.first_body,
                                  recorded_at=datetime.fromtimestamp(found.ts / 1000, tz=UTC),
                                  digest=read_envelope(held.raw_json)[0] if held else None)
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
    transcript: TranscriptRows | None = None,
    screen: TextScreen | None = None,
) -> OperationRoute:
    """Declare `message` on `POST /v1/intake/operations` and its read-back, beside memory's
    kinds. `answered` says whether a runner answers portal turns; until one does, every
    message is unavailable. A reply needs `transcript` and the messages read's `screen`."""
    messages = PortalMessages(lines=lines, access=access, primary_unit=primary_unit,
                              answered=answered, transcript=transcript, screen=screen)

    async def _submit(request: OperationRequest) -> OperationAnswer[MessageOperationItem]:
        body = request.payload
        if not isinstance(body, SendMessageOperation):
            raise TypeError("unexpected message operation payload")
        reply = body.reply_to
        answer = await messages.take(
            actor=_person(request.caller), operation_id=body.id, text=body.text,
            reply_to=None if reply is None else (reply.message_id, reply.part),
            about=None if body.about is None else AboutReference(body.about.kind, body.about.id))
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
