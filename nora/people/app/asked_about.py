"""A person a portal message was asked about: their name for whoever may see them, and for a turn
only somebody of the primary unit's rooms, since a portal room shows no affiliate unit."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from nora.agent.egress import released
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.people.app.people_in_reach import PeopleInReach


class AskedAboutPeople:
    def __init__(
        self, *, reach: PeopleInReach, primary_unit: Callable[[], str | None],
        screen: Callable[[str], str | None],
    ) -> None:
        self._reach = reach
        self._primary_unit = primary_unit
        self._screen = screen

    async def names(
        self, viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        """The names of those people `viewer` may see now, and with `room` only of those it may
        show too. Nobody is named while a change of their identity is not finished."""
        unit = None
        if room is not None and (unit := self._primary_unit()) is None:
            raise LookupError("no primary unit")
        seen = await self._reach.seen_by(viewer, unit=unit)
        if seen is None:
            raise LookupError("who the person may see is unavailable")
        return {ref: name for ref in about if (person := seen.people.get(ref.id)) is not None
                and not person.held
                and (name := short_name(released(person.name, self._screen) or "")) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """The person for a turn in the portal room `room`."""
        name = (await self.names(viewer, frozenset((about,)), room)).get(about)
        return None if name is None else AskedAbout(text=name)
