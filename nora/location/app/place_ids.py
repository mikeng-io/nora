"""Which saved place a name is, and which one a person may be told of by id, for an area that names
places by word."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Protocol

from nora.domain.rollup import NoRollupBuildError
from nora.location.app.places import PlaceReads
from nora.location.domain.places import place_handle
from nora.location.domain.saved_places import (
    CircleScope,
    ProvidedPlace,
    UnitPlace,
    name_key,
)

#: A saved place by its circle, empty for one a person saved for the unit, and its id there.
PlaceKey = tuple[str, str]
PlaceIds = Callable[[str, Collection[PlaceKey]], Awaitable[Mapping[PlaceKey, str]]]
#: Which saved place each name is, in a unit and among circles with every id of their people.
PlaceNames = Callable[
    [str, Mapping[str, Collection[str]], Collection[str]], Awaitable[Mapping[str, PlaceKey]]]


class NamedPlaces(Protocol):
    """What of the saved places a name is looked up among."""

    async def provided(self, scopes: frozenset[CircleScope]) -> tuple[ProvidedPlace, ...]: ...

    async def of_units(self, units: frozenset[str]) -> tuple[UnitPlace, ...]: ...

    async def lived_at(self, subjects: Collection[str]) -> frozenset[str]:
        """The provider's places these people live at, in whatever unit that was learned; raises
        NoRollupBuildError while nothing is."""
        ...


def told_place_ids(reads: PlaceReads) -> PlaceIds:
    """The id of each place the viewer may see now and nobody they see lives at. Any other is left
    out, so a place outside their reach and one that never was look alike."""

    async def _told(viewer: str, places: Collection[PlaceKey]) -> Mapping[PlaceKey, str]:
        shown = {place.id for place in await reads.shown(viewer) if place.kind != "home"}
        ids = {(circle, place): place_handle(circle, place) if circle else place
               for circle, place in places}
        return {key: place for key, place in ids.items() if place in shown}

    return _told


def place_names(store: NamedPlaces) -> PlaceNames:
    """The one saved place of a unit each name is. The provider's name wins over a person's. A name
    of several, or of where somebody lives, is answered as saved and with no place, and so is any
    of the provider's while homes are not known."""

    async def _named(
        unit: str, circles: Mapping[str, Collection[str]], names: Collection[str],
    ) -> Mapping[str, PlaceKey]:
        provided: dict[str, list[PlaceKey]] = {}
        for place in await store.provided(frozenset((circle, unit) for circle in circles)):
            provided.setdefault(name_key(place.name), []).append((place.circle_id, place.place_id))
        saved = {name_key(place.name): ("", place.id)
                 for place in await store.of_units(frozenset({unit}))}
        found = {name: provided.get(name_key(name)) or [saved[name_key(name)]] for name in names
                 if name_key(name) in provided or name_key(name) in saved}
        one = {name: places[0] for name, places in found.items() if len(places) == 1}
        among = {circle for circle, _ in one.values() if circle}
        try:
            homes = await store.lived_at(
                sorted({person for circle in among for person in circles[circle]}))
        except NoRollupBuildError:
            homes = frozenset(place for _, place in one.values())
        return dict.fromkeys(found, ("", "")) | {
            name: (circle, place) for name, (circle, place) in one.items()
            if not circle or place not in homes}

    return _named
