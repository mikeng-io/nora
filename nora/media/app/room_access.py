"""What one person may see of the files people sent, asked anew for every read: the rooms they may
view now, and their own direct lines. When somebody joined a room is never asked."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Protocol, TypeVar

from nora.domain.api import NamedRoom
from nora.domain.managed import CheckResult
from nora.media.app.gallery import NotVisible, Unsettled
from nora.media.domain.attachments import FileKey, FileScope, Room, SentFile

T = TypeVar("T")


class Named(Protocol):
    """Somebody who may be named now."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str | None: ...


class ViewerRooms(Protocol):
    """One viewer's access, as one question answers it."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def direct_units(self) -> frozenset[str]: ...

    @property
    def room_units(self) -> Mapping[tuple[str, str], str]: ...


@dataclass(frozen=True)
class Authority:
    """Who may see what, asked anew at every call. `ids` is every id of a person, None when unknown;
    `line_keys` the keys of the direct lines somebody is shown, by row; `closed` the graph ids of
    the messages in these units that are closed to somebody."""

    rooms: Callable[[str], Awaitable[ViewerRooms | CheckResult]]
    ids: Callable[[str], Awaitable[Collection[str] | None]]
    people: Callable[[Collection[str]], Awaitable[Mapping[str, Named]]]
    line_keys: Callable[[str, Collection[int]], Awaitable[Mapping[int, tuple[str, ...]]]]
    closed: Callable[[str, Collection[str]], Awaitable[frozenset[str]]]
    primary_room: Callable[[str, str], str]
    room_label: Callable[[str, str], str]

    async def _access(self, viewer: str) -> tuple[FileScope, frozenset[str]]:
        """What the viewer may see now, and the units they read."""
        found = await self.rooms(viewer)
        ids = await self.ids(viewer)
        if isinstance(found, CheckResult) or ids is None:
            raise Unsettled
        try:
            closed = await self.closed(viewer, found.units)
        except Exception as error:
            raise Unsettled from error
        return FileScope(
            rooms=frozenset(Room(*room, unit) for room, unit in found.room_units.items()
                            if unit in found.units),
            direct_units=found.direct_units & found.units, owners=frozenset({viewer, *ids}),
            closed=closed,
        ), found.units

    async def twice(
        self, viewer: str, load: Callable[[FileScope, frozenset[str]], Awaitable[T]],
    ) -> T:
        """`load`, asking for access before it and again after: a change makes it unavailable."""
        before = await self._access(viewer)
        loaded = await load(*before)
        if await self._access(viewer) != before:
            raise Unsettled
        return loaded

    def within(self, scope: FileScope, unit: str, room: str | None) -> FileScope:
        """The part of `scope` in one unit, and in one room when it is named."""
        rooms = frozenset(r for r in scope.rooms if r.unit == unit)
        if room is None:
            return replace(scope, rooms=rooms, direct_units=scope.direct_units & {unit})
        chosen = frozenset(r for r in rooms if self.named(r).id == room)
        if not chosen:
            raise NotVisible
        return replace(scope, rooms=chosen, direct_units=frozenset())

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
