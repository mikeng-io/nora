"""Which work on Nora's computers somebody may be shown: that of the rooms Clearance opens to them.
A computer is shared by the rooms of a unit, so each record of work keeps the rooms it is from."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from nora.domain.clearance import Clearance
from nora.domain.computer_events import COGNITION_ADAPTOR, DREAMER_ACTOR_PREFIX, ComputerEvent
from nora.domain.computer_sessions import ComputerSession
from nora.domain.lineage import room_ref, split_room

log = logging.getLogger("nora.computer.rooms")
Row = TypeVar("Row")

__all__ = [
    "UNIT_PASS_ACTOR", "OpenWork", "named_rooms", "open_work", "row_rooms", "task_rooms",
    "work_rooms",
]

#: Nora thinking over a whole unit. The room its tools are bound to is not where its work is from.
UNIT_PASS_ACTOR = f"{DREAMER_ACTOR_PREFIX}{COGNITION_ADAPTOR}"


def work_rooms(platform: str, conversation_id: str, actor: str) -> tuple[str, ...]:
    """The rooms a recorded call or session is from; none where its record cannot say."""
    ref = room_ref(platform, conversation_id) if platform else None
    return () if ref is None or actor == UNIT_PASS_ACTOR else (ref,)


def row_rooms(row: ComputerEvent | ComputerSession) -> tuple[str, ...]:
    return work_rooms(row.platform, row.conversation_id, row.actor)


def named_rooms(rooms: Any) -> tuple[str, ...]:
    """A kept list of rooms, or none where it is not one."""
    if not isinstance(rooms, list | tuple) or not all(isinstance(r, str) and r for r in rooms):
        return ()
    return tuple(rooms)


def task_rooms(origin: Mapping[str, Any]) -> tuple[str, ...]:
    """The rooms a queued piece of work is from: those it names, or the one that asked for it."""
    if "rooms" in origin:
        return named_rooms(origin["rooms"])
    return work_rooms(str(origin.get("platform") or ""), str(origin.get("conversation_id") or ""),
                      str(origin.get("actor") or ""))


@dataclass(frozen=True, slots=True)
class OpenWork:
    """The work given readers may be shown. `open_work` makes one."""

    clearance: Clearance
    #: The computer of the place itself, and the one of its unit. "" where there is none.
    own: str
    unit: str

    @property
    def scopes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(scope for scope in (self.own, self.unit) if scope))

    @property
    def rooms(self) -> frozenset[str]:
        """What a store searches within."""
        return self.clearance.rooms

    @property
    def unread(self) -> bool:
        """Whether more may be open than could be told, so nothing found is not «none»."""
        return self.clearance.unread

    @property
    def unit_rooms(self) -> tuple[str, ...]:
        """Every group of the unit by its full name: what a pass over the whole unit is from."""
        return tuple(sorted(r for r in self.clearance.groups if split_room(r)[0] is not None))

    def permits(self, rooms: Iterable[str], *, source: str, record: object = None) -> bool:
        """Whether a record from all of `rooms` is open. One that names none is open to nobody."""
        named = tuple(rooms)
        return bool(named) and all(
            self.clearance.permits(
                (), origin=room, source=source, record=None if record is None else str(record))
            for room in named)

    def kept(
        self, rows: Sequence[Row], rooms_of: Callable[[Row], Iterable[str]], *, source: str,
    ) -> list[Row]:
        """The guard on what a store found within `rooms`. It should never keep anything back."""
        kept = [row for row in rows if self.permits(
            rooms_of(row), source=source, record=getattr(row, "id", None))]
        if len(kept) < len(rows):
            log.error("%d row(s) of %s were found outside their clearance and kept back",
                      len(rows) - len(kept), source)
        return kept

    @property
    def shares_with_closed_rooms(self) -> bool:
        """Whether the place's computer is also that of a room which is closed to these readers.
        Its files and processes carry no room, so nothing tells whose they are."""
        return not self.own or (self.own == self.unit
                                and not self.clearance.groups <= self.clearance.rooms)


def open_work(clearance: Clearance | None, *, own: str, unit: str) -> OpenWork | None:
    """What these readers may be shown; None where nobody could tell who they are."""
    if clearance is None or not clearance.rooms:
        return None
    return OpenWork(clearance, own, unit)
