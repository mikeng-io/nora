"""Route declaration for `graph` `messages` on Nora's v1 API: the viewer's direct rooms."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from nora.conversation.app.direct_transcript import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    Attachment,
    DirectTranscriptReads,
    ShownMessage,
    TextScreen,
)
from nora.conversation.domain.direct_transcript import (
    AnswerState,
    DirectAccess,
    DirectRoomName,
    OwedTurns,
    TranscriptRows,
)
from nora.conversation.domain.line_files import FileKind
from nora.documents import DocumentBlobRef
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.asked_about import AboutKind, AboutNames
from nora.domain.cards import Card, encode_card_key
from nora.domain.spoken import SpokenState
from nora.domain.turn_step import TurnStep
from nora.domain.values import now_utc
from nora.web.v1 import BlobRef, CollectionRoute


class MessageListParams(BaseModel):
    """Typed query parameters for `GET /v1/graph/messages`: which direct room to read."""

    model_config = ConfigDict(extra="forbid")

    room: DirectRoomName


class MessageAttachment(BaseModel):
    """A file held for a line. Its bytes are read at `GET /v1/files/blobs/{key}`, by whoever the
    line is shown to and nobody else, as the type they prove to be."""

    id: str
    name: str | None = Field(
        None, description="As its sender named it; null when it has none that may be shown.")
    kind: FileKind = Field(
        description="`voice` was spoken as a voice note; a `file` is only ever a download.")
    sent_at: datetime
    blob: BlobRef


class MessageReplyTo(BaseModel):
    """The line of hers a person's portal line answers, and the part it kept while that line is
    still shown and still says it."""

    message_id: str
    part: str | None = None


class MessageAbout(BaseModel):
    """What a person's portal line was asked about, as it was sent."""

    kind: AboutKind
    id: str
    name: str | None = Field(
        None, description="What it is called now: a thread's sentence, a row's words, a "
        "document's title, or a person's or a place's name, cut short; null when the reader may "
        "not see it, it is gone, it has no words, or too much hangs on it to settle. A thread or "
        "a row of an affiliate unit has none; any other has one wherever the reader may see it.")


class MessageAnswer(BaseModel):
    """Where the answer a person's portal line is owed stands; never why it ended."""

    state: AnswerState
    step: TurnStep | None = Field(
        default=None,
        description="While `working`, what she is doing, as last recorded. `reading`: taking in "
        "the message, what belongs to it, or what she found. `looking`: looking something up. "
        "`writing`: putting a message into words, whichever room it is for. `drafting`: saying "
        "it in another room, which is known only once it is written. Null when none of these "
        "fits, when it is not recorded, and in every other state.")
    waits_for: Literal["model"] | None = Field(
        default=None,
        description="While `waiting`, what has to be there before she can answer: `model` while "
        "nobody has given her one. The message is kept, and she answers it then. Null when it "
        "only waits its turn, and in every other state.")


class MessageCard(BaseModel):
    """The part of a line of hers a person can use, in the shape a document has: `{blocks, root}`
    with a `Card` as its root, and the pictures it names. A record in it is an id alone: each is
    read by its own route, as its reader may see it then."""

    spec: dict[str, Any]
    blobs: list[DocumentBlobRef]


class MessageItem(BaseModel):
    """One line of the direct room that was read: the viewer's or Nora's."""

    id: str
    text: str | None = None
    sent_at: datetime
    #: `person` is always the reader: the room is their own.
    author: Literal["nora", "person"]
    platform: str
    attachments: list[MessageAttachment]
    #: On the person's own portal lines; null on every other line.
    reply_to: MessageReplyTo | None = None
    #: On the person's own portal lines; null on every other line.
    about: MessageAbout | None = None
    #: On the person's own portal lines; null on every other line.
    answer: MessageAnswer | None = None
    #: On a portal line of hers that carries one; the words say it all without it.
    card: MessageCard | None = None
    spoken: SpokenState | None = Field(
        default=None,
        description="On a line of a live call, null on every other: `open` while it is said, "
        "then `settled`, or `cut_off` where she was interrupted or the call was lost. Its text is "
        "a reading of sound and may be wrong.")
    camera: bool | None = Field(
        default=None,
        description="Whether the camera was on while a line of a live call was said; null where "
        "that is not known, and on every other line.")


def _to_card(row_id: str, card: Card) -> MessageCard:
    return MessageCard(spec=card.spec, blobs=[
        DocumentBlobRef(key=encode_card_key(int(row_id), sha), hash=sha) for sha in card.media])


def _to_attachment(file: Attachment, sent_at: datetime) -> MessageAttachment:
    return MessageAttachment(
        id=file.id, name=file.name, kind=file.kind, sent_at=sent_at,
        blob=BlobRef(key=file.key, hash=file.sha256, media_type=file.media_type, size=file.size,
                     width=file.width, height=file.height))


def _to_item(shown: ShownMessage) -> MessageItem:
    return MessageItem(
        id=shown.id,
        text=shown.text,
        sent_at=shown.said_at,
        author=shown.said_by,
        platform=shown.platform,
        attachments=[_to_attachment(a, shown.said_at) for a in shown.attachments],
        reply_to=None if shown.reply_to is None else MessageReplyTo(
            message_id=shown.reply_to.message_id, part=shown.reply_to.part),
        about=None if shown.about is None else MessageAbout(
            kind=shown.about.kind, id=shown.about.id, name=shown.about.name),
        answer=None if shown.answer is None else MessageAnswer(
            state=shown.answer.state, step=shown.answer.step,
            waits_for=shown.answer.waits_for),
        card=None if shown.card is None else _to_card(shown.id, shown.card),
        spoken=shown.spoken,
        camera=shown.camera,
    )


def messages_route(
    *,
    access: DirectAccess,
    primary_unit: Callable[[], str | None],
    rows: TranscriptRows,
    screen: TextScreen,
    turns: OwedTurns | None = None,
    about_names: AboutNames | None = None,
    clock: Callable[[], datetime] = now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> CollectionRoute[MessageItem]:
    """Declare the `graph` `messages` collection: one of the caller's own direct rooms, paged.
    Without `turns`, a person's portal lines read `unknown` and the page partial; without
    `about_names`, one asked about something has no name for it, and the page is partial too."""
    reads = DirectTranscriptReads(
        access=access, primary_unit=primary_unit, rows=rows, screen=screen, turns=turns,
        about_names=about_names, clock=clock, read_timeout=read_timeout,
    )

    async def _list_messages(request: ReadRequest) -> Read[Page[MessageItem]]:
        viewer = request.caller.person_id
        if viewer is None:
            raise ValueError("graph messages route requires a person caller")
        if not isinstance(request.params, MessageListParams):
            raise TypeError("list_messages requires MessageListParams")
        result = await reads.list_messages(
            viewer, room=request.params.room, cursor=request.cursor,
            limit=request.limit if request.limit is not None else DEFAULT_PAGE_LIMIT,
        )
        if result.payload is None:
            return cast("Read[Page[MessageItem]]", result)
        items = tuple(_to_item(entry) for entry in result.payload.items)
        page: Page[MessageItem] = replace(cast("Any", result.payload), items=items)
        return replace(cast("Any", result), payload=page)

    return CollectionRoute(
        contract=ContractName.GRAPH,
        collection="messages",
        stable_name="messages",
        summary="List the messages of one of the caller's own direct rooms with Nora.",
        item_type=MessageItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_messages,
        query_type=MessageListParams,
        paged=True,
    )
