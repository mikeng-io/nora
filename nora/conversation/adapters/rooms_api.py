"""Route declaration for `graph` `rooms` on Nora's v1 API: the shared rooms a reader may view, by
whose ids and units the other reads are narrowed. How one is looked after, `management` tells."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from nora.domain.api import (
    PEOPLE_AND_MCP,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.values import now_utc
from nora.web.v1 import CollectionRoute, open_to_mcp

log = logging.getLogger("nora.conversation.rooms_api")

_SOURCE = "graph.rooms"


class ViewedRoom(Protocol):
    """A group room somebody may view now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str | None: ...

    @property
    def platform(self) -> str: ...

    @property
    def unit(self) -> str: ...


#: The group rooms one person may view now; None where that cannot be told.
ViewedRooms = Callable[[str], Awaitable[Sequence[ViewedRoom] | None]]


@open_to_mcp("id", "name", "platform", "unit")
class ReaderRoomItem(BaseModel):
    """One shared room the caller may view. No private chat is among them."""

    id: str
    name: str | None = Field(description="Null when it cannot be told.")
    platform: str
    unit: str = Field(description="The unit it is in, by which the other reads are asked.")


def reader_rooms_route(
    viewed: ViewedRooms, *, clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[ReaderRoomItem]:
    """Declare the `graph` `rooms` collection for a signed-in person, and an MCP client."""

    def _answer(outcome: ReadOutcome, at: datetime, payload: Any = None) -> Read[Any]:
        told = outcome is not ReadOutcome.UNAVAILABLE
        return Read(outcome=outcome, payload=payload, observed_at=at, source=_SOURCE,
                    scope=Scope(kind=ScopeKind.SELF), complete=told,
                    failed_sources=() if told else (_SOURCE,))

    async def _rooms(request: ReadRequest) -> tuple[ReaderRoomItem, ...] | None:
        try:
            found = await viewed(request.caller.require_person_id("the rooms of a reader"))
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may name a room
            log.error("rooms unavailable: %s", type(exc).__name__)
            return None
        return None if found is None else tuple(
            ReaderRoomItem(id=room.id, name=room.name, platform=room.platform, unit=room.unit)
            for room in found)

    async def _list(request: ReadRequest) -> Read[Page[ReaderRoomItem]]:
        at, rooms = clock(), await _rooms(request)
        if rooms is None:
            return _answer(ReadOutcome.UNAVAILABLE, at)
        return _answer(ReadOutcome.OK, at, Page(items=rooms, order="unit,platform,id"))

    async def _get(request: ReadRequest) -> Read[ReaderRoomItem]:
        at, rooms = clock(), await _rooms(request)
        if rooms is None:
            return _answer(ReadOutcome.UNAVAILABLE, at)
        one = next((room for room in rooms if room.id == request.item_id), None)
        return _answer(ReadOutcome.OK if one else ReadOutcome.NOTHING_FOUND, at, one)

    return CollectionRoute(
        contract=ContractName.GRAPH, collection="rooms", stable_name="reader_rooms",
        summary="List the shared rooms the caller may view, each with its unit.",
        item_type=ReaderRoomItem, callers=PEOPLE_AND_MCP, list_handler=_list, item_handler=_get,
    )
