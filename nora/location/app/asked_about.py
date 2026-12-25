"""A saved place a portal message was asked about: its name for whoever may see it, and for a turn
only one of the primary unit, since a portal room shows no affiliate unit."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from nora.agent.egress import released
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.location.app.places import PlaceReads


class AskedAboutPlaces:
    def __init__(
        self, *, reads: PlaceReads, primary_unit: Callable[[], str | None],
        screen: Callable[[str], str | None],
    ) -> None:
        self._reads = reads
        self._primary_unit = primary_unit
        self._screen = screen

    async def names(
        self, viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        """The names of those places `viewer` may see now, and with `room` only of those it may
        show too."""
        unit = None
        if room is not None and (unit := self._primary_unit()) is None:
            raise LookupError("no primary unit")
        shown = {place.id: place.name for place in await self._reads.shown(viewer)
                 if unit is None or unit in place.units}
        return {ref: name for ref in about if (called := shown.get(ref.id)) is not None
                and (name := short_name(released(called, self._screen) or "")) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """The place for a turn in the portal room `room`."""
        name = (await self.names(viewer, frozenset((about,)), room)).get(about)
        return None if name is None else AskedAbout(text=name)
