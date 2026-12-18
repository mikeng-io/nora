"""Everything a reflection may look up or work out, beside its graph tools.

Nothing here reaches a person: a reflection reads, and uses her own computer and
browser, whose results come back to the pass alone.
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

import nora.documents as document_area
from nora.agent.dreamer import AdaptorGrant, DreamToolSource
from nora.agent.ports import adapt
from nora.agent.room_routing import route_by_room
from nora.domain.computer_events import COGNITION_ADAPTOR
from nora.domain.documents import DocumentAuthority
from nora.infra.social.policy import LiveReadBudget
from nora.memory import PassScope
from nora.policy import Conversation

#: Her own computer and browser. None of these shows a person anything.
PRIVATE_ACTS = frozenset({
    "computer_run", "computer_write", "computer_edit", "computer_import",
    "computer_capture", "web_browse",
})
#: Read-only tools a reflection is still not given: `document_read` is bound below with
#: the read-only authority and a GIF search only prepares a message.
NOT_OFFERED = frozenset({
    "graph_search", "graph_read", "tool_load", "document_list", "document_read",
    "gif_search", "subagent_list", "subagent_read",
})
#: Reads a replayed pass is not given, each with no as-of path: the live world (a call would
#: leave the network guard), the current mobility build, saved places (bounded by last sighting,
#: so a past instant sees none), current-state social items and media bytes custody cannot date.
NOT_REPLAYED = frozenset({
    "web_browse", "web_search", "web_fetch", "social_fetch", "social_search",
    "weather_read", "parking_read", "parking_search", "transit_read",
    "route_search", "place_read", "activity_read", "file_fetch", "music_read",
    "location_query", "routine_read", "place_list", "social_read", "media_fetch",
})
#: Answers that are the same from every room of the unit.
SAME_FROM_ANY_ROOM = frozenset({
    "web_search", "social_search", "weather_read", "parking_read",
    "math_run", "clock_read", "version_list", "version_read",
    "computer_read", "computer_session_list",
}) | (PRIVATE_ACTS - {"computer_import"})


class WakeLookups:
    def __init__(
        self, source: DreamToolSource,
        rooms: Callable[[str], Awaitable[Mapping[str, Conversation]]], documents: Any = None,
        *, replaying: bool = False,
    ) -> None:
        self._source = source
        self._rooms = rooms
        self._documents = documents
        self._replaying = replaying
        self._withheld = NOT_OFFERED | (NOT_REPLAYED if replaying else frozenset())

    async def bind(self, scope: PassScope, now: datetime) -> list[Any]:
        """The tools for this pass. A direct room's reflection gets none: that design is open."""
        if not scope.room.whole_unit:
            return []
        rooms = await self._rooms(scope.unit)
        if not rooms:
            return []
        names = (self._source.read_only() | PRIVATE_ACTS) - self._withheld
        grant = AdaptorGrant(home_room=True, acts=PRIVATE_ACTS, social_budget=LiveReadBudget())
        shared = self._build(next(iter(rooms.values())), names & SAME_FROM_ANY_ROOM, now, grant)
        return [*shared, *route_by_room({
            label: [*self._build(room, names - SAME_FROM_ANY_ROOM, now, grant),
                    *self._document_read(room, now)]
            for label, room in rooms.items()
        })]

    def _build(
        self, room: Conversation, names: frozenset[str], now: datetime, grant: AdaptorGrant,
    ) -> list[Any]:
        # A replayed pass reads as of its own instant; a live one reads the running clock.
        return self._source.build(
            key=room.primary_id, names=names, adaptor=COGNITION_ADAPTOR,
            grant=grant,
            clock=(lambda: now) if self._replaying else None,
        )

    def _document_read(self, room: Conversation, now: datetime) -> list[Any]:
        if self._documents is None:
            return []
        authority = DocumentAuthority(
            room.unit, frozenset((room.platform, id_) for id_ in room.ids), 0,
            as_of_ms=int(now.timestamp() * 1000), read_only=True,
        )
        return [adapt(document_area.wire.room_document_read(
            self._documents, authority, room.platform, room.primary_id,
        ))]
