"""What one person may see of the files people sent, by their own clearance, and what is told beside
a file: its room, who sent it, and the key a direct line's file is opened by."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Protocol, TypeVar

from nora.agent.own_pages import OwnClearances, for_outside
from nora.domain.api import NamedRoom
from nora.media.app.gallery import NotVisible, Unsettled
from nora.media.domain.attachments import FileKey, FileScope, Room, SentFile

T = TypeVar("T")


class Named(Protocol):
    """Somebody who may be named now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str | None: ...


@dataclass(frozen=True)
class Authority:
    """What somebody's own clearance opens of the files people sent, asked anew at every call.
    `line_keys` has the keys of the direct lines somebody is shown, by row."""

    clearances: OwnClearances
    people: Callable[[Collection[str]], Awaitable[Mapping[str, Named]]]
    line_keys: Callable[[str, Collection[int]], Awaitable[Mapping[int, tuple[str, ...]]]]
    primary_room: Callable[[str, str], str]
    room_label: Callable[[str, str], str]

    def for_outside(self) -> Authority:
        """The same for an MCP client: group rooms alone, and no line of a private chat."""
        async def _no_lines(_viewer: str, _rows: Collection[int]) -> Mapping[int, tuple[str, ...]]:
            return {}

        return replace(self, clearances=for_outside(self.clearances), line_keys=_no_lines)

    async def twice(
        self, viewer: str, load: Callable[[FileScope], Awaitable[T]], *, unit: str | None = None,
    ) -> T:
        """`load` within the viewer's clearance, of `unit` alone if given, asked for before it and
        again after: a change makes it unavailable."""
        before = await self.clearances(viewer, unit)
        loaded = await load(FileScope(before))
        if await self.clearances(viewer, unit) != before:
            raise Unsettled
        return loaded

    def within(self, scope: FileScope, unit: str, room: str | None) -> FileScope:
        """`scope`, in one room of its unit when it is named."""
        if unit not in scope.clearances:
            raise NotVisible
        if room is None:
            return scope
        chosen = frozenset(one for one in scope.groups() if self.named(one).id == room)
        if not chosen:
            raise NotVisible
        return replace(scope, only=chosen)

    def named(self, room: Room) -> NamedRoom:
        return NamedRoom.of(
            (room.platform, room.conversation_id), self.room_label, self.primary_room)

    async def direct_keys(self, viewer: str, files: Collection[SentFile]) -> dict[FileKey, str]:
        """What the bytes of each direct room's file among `files` are read under; one whose line
        the viewer is not shown has none."""
        direct = [file for file in files if file.room is None]
        lines = await self.line_keys(viewer, {file.row for file in direct}) if direct else {}
        found = {file.key: next(iter(lines.get(file.row, ())[file.key.position - 1:]), None)
                 for file in direct}
        return {key: opens for key, opens in found.items() if opens is not None}
