"""Which saved places one person may be told of by id, for a read that names places by word."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping

from nora.location.app.positions import PositionReads
from nora.location.domain.places import place_handle

#: A saved place by its circle, its unit and its id there.
PlaceKey = tuple[str, str, str]
PlaceIds = Callable[[str, Collection[PlaceKey]], Awaitable[Mapping[PlaceKey, str]]]


def told_place_ids(reads: PositionReads) -> PlaceIds:
    """The id of each place in a circle the viewer shares now; any other is left out, so a place
    outside their reach and one that never was look alike."""

    async def _told(viewer: str, places: Collection[PlaceKey]) -> Mapping[PlaceKey, str]:
        shared = await reads.shared_circles(viewer)
        return {(circle, unit, place): place_handle(circle, place)
                for circle, unit, place in places if (circle, unit) in shared}

    return _told
