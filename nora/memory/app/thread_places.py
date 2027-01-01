"""Where a matter takes place, as a page tells it: a place by the name it was given, and which saved
one it is only for whoever may be told that."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass

from nora.memory.domain.events import EventPlace

log = logging.getLogger("nora.memory.threads")

#: A saved place by its circle, empty for one of the unit's own, and its id there; and the ids of
#: those a viewer may be told.
PlaceKey = tuple[str, str]
PlaceIds = Callable[[str, Collection[PlaceKey]], Awaitable[Mapping[PlaceKey, str]]]


@dataclass(frozen=True)
class ShownPlace:
    """A place of an event by the name it was given, with its id for who may be told it, and the
    latitude and longitude that a map search gave for a public one."""

    id: str | None
    name: str | None
    point: tuple[float, float] | None = None
    words: str | None = None


def saved_keys(places: Iterable[EventPlace]) -> tuple[PlaceKey, ...]:
    """The saved places among `places`, whoever may be told which they are."""
    return tuple((place.circle_id or "", place.place_id)
                 for place in places if place.place_id is not None)


async def told_places(
    place_ids: PlaceIds | None, seconds: float, viewer: str, named: Collection[PlaceKey], *,
    source: str,
) -> Mapping[PlaceKey, str]:
    """The ids of the saved places `viewer` may be told; none when they cannot be read."""
    if place_ids is None or not named:
        return {}
    try:
        async with asyncio.timeout(seconds):
            return await place_ids(viewer, tuple(dict.fromkeys(named)))
    except Exception as exc:  # noqa: BLE001 — a place is withheld; names nobody and no place
        log.warning("%s: places withheld, error=%s", source, type(exc).__name__)
        return {}


def shown_places(
    places: Iterable[EventPlace], ids: Mapping[PlaceKey, str], safe: Callable[[str], str | None],
) -> tuple[ShownPlace, ...]:
    """Each with its point and what to search for; a saved place says neither, for it may be
    hidden."""
    return tuple(
        ShownPlace(ids.get((place.circle_id or "", place.place_id)), safe(place.name))
        if place.place_id is not None else ShownPlace(
            None, safe(place.name), place.point,
            place.town and safe(f"{place.name} {place.town}"))
        for place in places)
