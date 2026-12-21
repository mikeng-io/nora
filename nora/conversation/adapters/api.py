"""Route declaration for `graph` `messages` on Nora's v1 API: the signed-in person's direct room."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

from pydantic import BaseModel

from nora.conversation.app.direct_transcript import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    DirectTranscriptReads,
    ShownMessage,
    TextScreen,
)
from nora.conversation.domain.direct_transcript import DirectScopeSource, TranscriptRows
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.managed_ports import BindingStore
from nora.web.v1 import CollectionRoute


class MessageAttachment(BaseModel):
    """A file held for a line, by content key; the bytes are the `media` contract's."""

    key: str
    media_type: str


class MessageItem(BaseModel):
    """One line of the viewer's direct room with Nora, on whichever account it was said."""

    id: str
    text: str | None = None
    said_at: datetime
    said_by: Literal["nora", "person"]
    person_id: str | None = None
    platform: str
    attachments: list[MessageAttachment]


def _to_item(shown: ShownMessage) -> MessageItem:
    return MessageItem(
        id=shown.id,
        text=shown.text,
        said_at=shown.said_at,
        said_by=shown.said_by,
        person_id=shown.person_id,
        platform=shown.platform,
        attachments=[
            MessageAttachment(key=a.key, media_type=a.media_type) for a in shown.attachments
        ],
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


def messages_route(
    *,
    scope: DirectScopeSource,
    rows: TranscriptRows,
    bindings: BindingStore,
    screen: TextScreen,
    clock: Callable[[], datetime] = _now_utc,
    read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> CollectionRoute[MessageItem]:
    """Declare the `graph` `messages` collection: the caller's own direct room, paged."""
    reads = DirectTranscriptReads(
        scope=scope, rows=rows, bindings=bindings, screen=screen,
        clock=clock, read_timeout=read_timeout,
    )

    async def _list_messages(request: ReadRequest) -> Read[Page[MessageItem]]:
        viewer = request.caller.person_id
        if viewer is None:
            raise ValueError("graph messages route requires a person caller")
        result = await reads.list_messages(
            viewer, cursor=request.cursor,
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
        paged=True,
    )
