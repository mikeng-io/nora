"""Who is told that a document changed: a person whose rooms, named to them, hold its room.

A room open to anyone names nobody, and a room someone left no longer names them, so its
document's maker is not told of its changes; losing it is access changed for them as for anyone.
The next ordinary read decides what they may still open.
"""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeView
from nora.domain.documents import RoomKey


@dataclass(frozen=True)
class NamedRoomsView:
    """The rooms that name one person, as one access answer gave them."""

    rooms: frozenset[RoomKey]

    def sees(self, change: Change) -> bool:
        """Only a documents change in a room that names this person."""
        if change.contract is not ContractName.DOCUMENTS or len(change.scope) != 2:
            return False
        return (change.scope[0], change.scope[1]) in self.rooms

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, NamedRoomsView) or not earlier.rooms <= self.rooms

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, NamedRoomsView) and not self.rooms <= earlier.rooms
