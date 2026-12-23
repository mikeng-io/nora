"""Route declaration for `graph` `messages` on Nora's v1 API: the viewer's direct rooms."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from nora.conversation.app.direct_transcript import (
    DEFAULT_READ_TIMEOUT_SECONDS,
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
from nora.documents import DocumentBlobRef
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.cards import Card, encode_card_key
from nora.domain.turn_step import TurnStep
from nora.web.v1 import CollectionRoute


class MessageListParams(BaseModel):
    """Typed query parameters for `GET /v1/graph/messages`: which direct room to read."""

    model_config = ConfigDict(extra="forbid")

    room: DirectRoomName


class MessageAttachment(BaseModel):
    """A file held for a line, by content key; the bytes are the `media` contract's."""

    key: str
    media_type: str


class MessageReplyTo(BaseModel):
    """The line of hers a person's portal line answers, and the part it kept while that line is
    still shown and still says it."""

    message_id: str
    part: str | None = None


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
    answer: MessageAnswer | None = None
    #: On a portal line of hers that carries one; the words say it all without it.
    card: MessageCard | None = None


def _to_card(row_id: str, card: Card) -> MessageCard:
    return MessageCard(spec=card.spec, blobs=[
        DocumentBlobRef(key=encode_card_key(int(row_id), sha), hash=sha) for sha in card.media])


def _to_item(shown: ShownMessage) -> MessageItem:
    return MessageItem(
        id=shown.id,
        text=shown.text,
        sent_at=shown.said_at,
        author=shown.said_by,
        platform=shown.platform,
        attachments=[
            MessageAttachment(key=a.key, media_type=a.media_type) for a in shown.attachments
        ],
        reply_to=None if shown.reply_to is None else MessageReplyTo(
            message_id=shown.reply_to.message_id, part=shown.reply_to.part),
        answer=None if shown.answer is None else MessageAnswer(
            state=shown.answer.state, step=shown.answer.step),
        card=None if shown.card is None else _to_card(shown.id, shown.card),
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


def messages_route(
    *,
    access: DirectAccess,
    primary_unit: Callable[[], str | None],
    rows: TranscriptRows,
    screen: TextScreen,
    turns: OwedTurns | None = None,
    clock: Callable[[], datetime] = _now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> CollectionRoute[MessageItem]:
    """Declare the `graph` `messages` collection: one of the caller's own direct rooms, paged.
    Without `turns`, a person's portal lines read `unknown` and the page partial."""
    reads = DirectTranscriptReads(
        access=access, primary_unit=primary_unit, rows=rows, screen=screen, turns=turns,
        clock=clock, read_timeout=read_timeout,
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
        item_type=MessageItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_messages,
        query_type=MessageListParams,
        paged=True,
    )
