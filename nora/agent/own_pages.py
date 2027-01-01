"""What somebody's own pages may show them: in each unit, what their private chat with Nora may."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from typing import Protocol

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.domain.clearance import Clearance, whose_open
from nora.domain.lineage import RenderRoom
from nora.domain.managed import AccessUnreadError


class OwnClearances(Protocol):
    def __call__(self, person: str, unit: str | None = None) -> Awaitable[Mapping[str, Clearance]]:
        """The clearance of one person's own pages, by unit: `unit` alone, or each in which there
        is something they may know. Raises when a list of people could not be read."""
        ...


def for_outside(clearances: OwnClearances) -> OwnClearances:
    """`clearances` for an MCP client of the person: what of each may leave Nora."""
    async def _narrowed(person: str, unit: str | None = None) -> Mapping[str, Clearance]:
        found = await clearances(person, unit)
        narrow = {one: clearance.for_outside() for one, clearance in found.items()}
        return {one: clearance for one, clearance in narrow.items() if clearance.rooms}

    return _narrowed


class OwnPages:
    """Satisfies `OwnClearances`, asked anew at every call."""

    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._access = access
        self._readers = Readers(access, lineage)

    async def __call__(self, person: str, unit: str | None = None) -> Mapping[str, Clearance]:
        return {one: clearance for one, (_, clearance) in (await self._read(person, unit)).items()}

    async def _read(
        self, person: str, unit: str | None,
    ) -> dict[str, tuple[RenderRoom, Clearance]]:
        if self._access.is_file_backend:
            raise AccessUnreadError("a page needs somebody who signed in")
        chat = self._readers.lineage.portal_room(person)
        units = {room.unit for room in self._readers.lineage.rooms} | (
            {chat.unit} if chat is not None else set())
        # A unit all of whose rooms are missing is in no list of units.
        self._raise_unlisted(unit)
        found: dict[str, tuple[RenderRoom, Clearance]] = {}
        for one in sorted(units if unit is None else units & {unit}):
            target, clearance = await self._readers.clearance_of(person, one)
            if clearance.unread:
                raise AccessUnreadError("who is in a room could not be read")
            if clearance.rooms:
                found[one] = target, clearance
        self._raise_unlisted(unit)  # A listing may have run out meanwhile.
        return found

    async def whose(self, kind: str, person: str, unit: str) -> frozenset[str]:
        """Whose own things of `kind`, such as what they play, one person's own pages may tell in
        `unit`; nobody's where it is no unit of theirs. Raises when a list could not be read."""
        found = (await self._read(person, unit)).get(unit)
        return frozenset() if found is None else whose_open(*found, unit, kind)

    def _raise_unlisted(self, unit: str | None) -> None:
        missing = self._readers.lineage.unlisted_units()
        if missing if unit is None else unit in missing:
            raise AccessUnreadError("some rooms could not be listed")

    async def of_the_chat(
        self, person: str, unit: str | None = None,
    ) -> Mapping[str, Clearance]:
        """The same in the one unit that holds their web chat: in it nothing of another is told."""
        chat = self._readers.lineage.portal_room(person)
        if chat is None or unit not in (None, chat.unit):
            return {}
        return await self(person, chat.unit)
