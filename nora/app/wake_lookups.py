"""Everything a reflection may look up or work out, beside its graph tools.

Nothing here reaches a person: a reflection reads, and uses her own computer and
browser, whose results come back to the pass alone.
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from functools import partial
from typing import Any

import nora.documents as document_area
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import tools_in_classes
from nora.agent.dreamer import AdaptorGrant, DreamToolSource
from nora.agent.ports import adapt
from nora.agent.room_routing import CheckedTool, UnansweredTool, route_by_room
from nora.agent.surface import PASS_CLASSES
from nora.domain.computer_events import COGNITION_ADAPTOR
from nora.domain.documents import DocumentAuthority, RoomKey
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.infra.social.policy import LiveReadBudget
from nora.memory import PassScope
from nora.policy import Conversation

#: Looks wired separately for reflection (`document_read` below; the floor carries the index).
_SEPARATELY_WIRED_LOOKS = frozenset({"document_read", "document_list"})


def same_from_any_room() -> frozenset[str]:
    """Answers that are the same from every room of the unit: what the catalogue declares, an
    enabled plugin's entries included, and the workspace reads."""
    return frozenset(
        name for name, spec in NATIVE_TOOLS.items() if spec.same_from_any_room
    ) | (tools_in_classes("workspace") - {"computer_import"})


def _wake_lookup_names(*, allow_workspace: bool) -> frozenset[str]:
    """Derive reflection lookup names from tool classes and subject-notice flags."""
    classes = PASS_CLASSES["wake"] - {"graph"}  # the graph tools are bound by the wake itself
    if not allow_workspace:
        classes -= {"workspace"}
    return frozenset(
        name
        for name, spec in NATIVE_TOOLS.items()
        if spec.tool_class in classes
        and not spec.reported_to_subject
        and name not in _SEPARATELY_WIRED_LOOKS
    )


def _answers_as_of(name: str) -> bool:
    spec = NATIVE_TOOLS.get(name)
    return spec is not None and spec.as_of


class WakeLookups:
    def __init__(
        self, source: DreamToolSource,
        rooms: Callable[[str], Awaitable[Mapping[str, Conversation]]], documents: Any = None,
        *, replaying: bool = False,
        direct_rooms: (
            Callable[[PassScope], Awaitable[tuple[Conversation | None, Mapping[str, Conversation]]]]
            | None
        ) = None,
        may_read: Callable[[PassScope, str | None], Awaitable[bool]] | None = None,
    ) -> None:
        self._source = source
        self._rooms = rooms
        self._documents = documents
        self._replaying = replaying
        self._direct_rooms = direct_rooms
        self._may_read = may_read

    async def bind(self, scope: PassScope, now: datetime) -> list[Any]:
        """Bind reflection tools from tool classes for a unit or direct room pass."""
        if not scope.room.whole_unit:
            return await self._bind_direct(scope, now)
        rooms = await self._rooms(scope.unit)
        if not rooms:
            return []
        names = _wake_lookup_names(allow_workspace=True)
        same = same_from_any_room()
        social_budget = LiveReadBudget()
        shared = self._build(
            next(iter(rooms.values())), names & same, now,
            allow_workspace=True, social_budget=social_budget,
        )
        return [*shared, *route_by_room({
            label: [
                *self._build(
                    room, names - same, now, allow_workspace=True, social_budget=social_budget,
                ),
                *self._document_read(room, now, None),
            ]
            for label, room in rooms.items()
        })]

    async def _bind_direct(self, scope: PassScope, now: datetime) -> list[Any]:
        """Bind looks for a direct room's reflection: no workspace and no subject-reported look."""
        may_read = self._may_read
        if self._direct_rooms is None or may_read is None:
            return []
        dm_room, doc_rooms = await self._direct_rooms(scope)
        if dm_room is None:
            return []

        def checked(tools: list[Any], label: str | None = None) -> list[Any]:
            """Each call needs the holder's grant, and for a document its room, as of now."""
            return [CheckedTool(tool, partial(may_read, scope, label)) for tool in tools]

        names = _wake_lookup_names(allow_workspace=False)
        looks = checked(self._build(
            dm_room, names, now, allow_workspace=False, conversation_type="dm",
            social_budget=LiveReadBudget(),
        ))
        if not doc_rooms or self._documents is None:
            return looks
        return [
            *looks,
            *route_by_room({
                label: checked(self._document_read(
                    room, now, (dm_room.platform, dm_room.primary_id)), label)
                for label, room in sorted(doc_rooms.items())
            }),
        ]

    async def proactive_summary(self, scope: PassScope, now: datetime) -> str:
        """Compact per-room list of what a proactive pass could do as things stand."""
        if scope.room.whole_unit:
            rooms = dict(sorted((await self._rooms(scope.unit)).items()))
        elif self._direct_rooms is not None:
            dm_room, _ = await self._direct_rooms(scope)
            if dm_room is None:
                return ""
            rooms = {room_handle(room_key(dm_room.platform, dm_room.primary_id)): dm_room}
        else:
            return ""
        if not rooms:
            return ""
        lines = ["Proactive acts per room:"]
        for label, room in rooms.items():
            tools = await self._source.proactive_room_tools(
                platform=room.platform,
                conversation_id=room.primary_id,
                conversation_type="group" if scope.room.whole_unit else "dm",
                proactive=room.proactive,
                now=now,
            )
            listing = ", ".join(tools) if tools else "none"
            lines.append(f"- {label}: {listing}")
        return "\n".join(lines)

    def _build(
        self, room: Conversation, names: frozenset[str], now: datetime, *,
        allow_workspace: bool, conversation_type: str | None = None,
        social_budget: LiveReadBudget | None = None,
    ) -> list[Any]:
        # A replayed pass is offered what a live one is and reads as of its own instant. What
        # cannot do that is listed and answers `unavailable`, so nothing of today gets in.
        acts = tools_in_classes("workspace") if allow_workspace else frozenset()
        tools = self._source.build(
            key=room.primary_id, names=names, adaptor=COGNITION_ADAPTOR,
            grant=AdaptorGrant(home_room=True, acts=acts, social_budget=social_budget),
            clock=(lambda: now) if self._replaying else None,
            conversation_type=conversation_type,
        )
        if not self._replaying:
            return tools
        return [tool if _answers_as_of(tool.tool_name) else UnansweredTool(tool) for tool in tools]

    def _document_read(
        self, room: Conversation, now: datetime, chat: RoomKey | None,
    ) -> list[Any]:
        """Its room's documents, for a reflection over the unit or over the private `chat`."""
        if self._documents is None:
            return []
        authority = DocumentAuthority(
            room.unit, frozenset((room.platform, id_) for id_ in room.ids), 0,
            as_of_ms=int(now.timestamp() * 1000), read_only=True, alone=True, chat=chat,
        )
        return [adapt(document_area.wire.room_document_read(
            self._documents, authority, room.platform, room.primary_id,
        ))]
