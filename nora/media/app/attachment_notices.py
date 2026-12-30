"""Who is told that the files people sent changed: whoever may view the group room, or the holder
of a direct one."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from nora.domain.changes import Change, ChangeView
from nora.domain.clearance import Clearance
from nora.domain.lineage import room_key


class UnitScope(Protocol):
    """What one person may see in one unit, as the member authority minted it."""

    @property
    def viewer_ids(self) -> frozenset[str]: ...

    @property
    def viewed(self) -> frozenset[str]: ...

    @property
    def clearance(self) -> Clearance: ...

    @property
    def known(self) -> Mapping[str, str]: ...


class UnitScopes(Protocol):
    @property
    def scopes(self) -> Mapping[str, UnitScope]: ...


@dataclass(frozen=True)
class AttachmentsView:
    """The rooms of each unit whose files one person may see: each address of a group room they
    may view, and every id of theirs where they hold a direct one."""

    rooms: frozenset[tuple[str, str]]
    direct: frozenset[tuple[str, str]]

    def sees(self, change: Change) -> bool:
        if len(change.scope) == 2:
            return (change.scope[0], change.scope[1]) in self.direct
        unit, platform, conversation_id = change.scope
        return (unit, room_key(platform, conversation_id)) in self.rooms

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, AttachmentsView) or not (
            earlier.rooms <= self.rooms and earlier.direct <= self.direct)

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, AttachmentsView) and earlier.lost_since(self)


def attachments_view(holdings: UnitScopes) -> AttachmentsView:
    """Whose files a person may see, from the scopes the holdings feed asked for."""
    return AttachmentsView(
        rooms=frozenset((unit, ref) for unit, scope in holdings.scopes.items()
                        for ref, key in scope.known.items() if key in scope.viewed),
        direct=frozenset((unit, person) for unit, scope in holdings.scopes.items()
                         if scope.clearance.here for person in scope.viewer_ids))
