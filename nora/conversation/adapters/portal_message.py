"""The `intake` `message` operation on Nora's v1 API, and the portal room's lines in Postgres:
found by their operation, written in one transaction with the turn they are owed."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.conversation.app.direct_transcript import TextScreen
from nora.conversation.app.portal_message import PortalMessages
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.conversation.domain.portal_message import (
    ATTACHMENTS_MAX,
    FILE_NAME_MAX_CHARS,
    MESSAGE_MAX_CHARS,
    AttachedFile,
    FilesTaken,
    PortalLine,
    PortalMessageRecord,
    SentFiles,
    UnknownFileError,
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

#: Room for a text and a picked part of `MESSAGE_MAX_CHARS` four-byte characters each, the names
#: of `ATTACHMENTS_MAX` files, and the rest of the body.
MESSAGE_BODY_BYTES = 57_344

#: The longest id a message may be asked about: a thread's address is a token like a cursor.
ABOUT_ID_MAX = MAX_CURSOR_LENGTH

#: Writes the owed turn in the line's transaction: `(conn, message, row_id)`.
OweTurn = Callable[[AsyncConnection, NormalizedMessage, int], Awaitable[None]]
#: Takes uploads for a line in its transaction, `(conn, owners, keys)`: whether each was there.
TakeFiles = Callable[[AsyncConnection, frozenset[str], frozenset[UUID]], Awaitable[bool]]


#: Control characters, lone surrogates, and what turns the direction of the text around it.
_UNSEEN = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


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


class Attached(BaseModel):
    """A file sent with a message, by the key it was put under at `PUT /v1/files/blobs/{key}`.
    `voice` says it was spoken into the client as a voice note, not picked as a file."""

    model_config = ConfigDict(extra="forbid", strict=True)

    key: UUID
    name: str | None = Field(default=None, min_length=1, max_length=FILE_NAME_MAX_CHARS)
    voice: bool = False

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or _UNSEEN.search(value)):
            raise ValueError("name must not be blank, nor hold what cannot be seen")
        return value


class SendMessageOperation(BaseModel):
    """Typed request body for `message`: what the signed-in person says to Nora, with files or
    without. The room, the sender and the time are Nora's to stamp, never the request's."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["message"]
    text: str = Field(description="Empty only when the message carries a file.")
    reply_to: ReplyTo | None = None
    about: About | None = None
    attachments: list[Attached] = Field(
        default_factory=list, max_length=ATTACHMENTS_MAX,
        description="The files it carries, in the order they are shown. A file goes with one "
        "message; a key that names none of the sender's own is rejected.")

    @field_validator("text")
    @classmethod
    def _valid_text(cls, value: str) -> str:
        text = value.strip()
        if len(text) > MESSAGE_MAX_CHARS or "\x00" in text:
            raise ValueError(f"text must be at most {MESSAGE_MAX_CHARS} characters once trimmed")
        return text

    @model_validator(mode="after")
    def _says_something_once(self) -> SendMessageOperation:
        if not self.text and not self.attachments:
            raise ValueError("a message needs a text or a file")
        if len({file.key for file in self.attachments}) != len(self.attachments):
            raise ValueError("a file is attached once")
        return self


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

    def __init__(
        self, *, records: Any, owe_turn: OweTurn, take_files: TakeFiles | None = None,
    ) -> None:
        self._records = records
        self._owe_turn = owe_turn
        self._take_files = take_files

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

    async def record(
        self, message: NormalizedMessage, *, person_id: str, files: FilesTaken | None = None,
    ) -> int:
        async def _with_line(conn: AsyncConnection, row_id: int) -> None:
            if files is not None and (
                self._take_files is None
                or not await self._take_files(conn, files.owners, files.keys)
            ):
                raise UnknownFileError
            await self._owe_turn(conn, message, row_id)

        row_id: int = await self._records.append(
            message=message, person_id=person_id, tx_hook=_with_line, owner_required=True)
        return row_id


def message_operations_route(
    *,
    lines: Any,
    access: DirectAccess,
    primary_unit: Callable[[], str | None],
    answered: bool,
    transcript: TranscriptRows | None = None,
    screen: TextScreen | None = None,
    files: SentFiles | None = None,
) -> OperationRoute:
    """Declare `message` on `POST /v1/intake/operations` and its read-back. Until a runner answers
    portal turns (`answered`) every message is unavailable; a reply needs `transcript` and the
    messages read's `screen`, an attachment `files`."""
    messages = PortalMessages(lines=lines, access=access, primary_unit=primary_unit,
                              answered=answered, transcript=transcript, screen=screen,
                              files=files)

    async def _submit(request: OperationRequest) -> OperationAnswer[MessageOperationItem]:
        body = request.payload
        if not isinstance(body, SendMessageOperation):
            raise TypeError("unexpected message operation payload")
        reply = body.reply_to
        answer = await messages.take(
            actor=_person(request.caller), operation_id=body.id, text=body.text,
            reply_to=None if reply is None else (reply.message_id, reply.part),
            about=None if body.about is None else AboutReference(body.about.kind, body.about.id),
            attachments=tuple(AttachedFile(f.key, f.name, f.voice) for f in body.attachments),
            client_sign_in=request.caller.client_sign_in_id)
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
