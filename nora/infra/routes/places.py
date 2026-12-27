"""Resolve place names without access to personal locations. The tool layer checks names against
the roster because this resolver knows places alone.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

from nora.domain.connections import NoOutsideKeyError, OutsideKey, key_now

from .http import post_json

log = logging.getLogger("nora.routes")

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"

# Keep the mask narrow because fields are billable. Coordinates serve internal routing only.
PLACES_FIELD_MASK = (
    "places.id,places.displayName,places.location,places.formattedAddress,"
    "places.rating,places.priceLevel,places.currentOpeningHours.openNow"
)

# Cluster nearby entrances because Google can represent one venue by several points.
SAME_PLACE_RADIUS_M = 150.0

# Require multiple distant alternatives because a single runner-up can be an alias of the top
# place.
MIN_AMBIGUOUS_OTHERS = 2

# How many candidate names an ambiguous resolution offers back. Enough to ask
# with; not a directory.
MAX_CANDIDATES = 5

# How many results to ask Google for. Small on purpose: the resolver needs the
# top hit and just enough neighbours to tell "one place" from "many", and every
# result past that is field-mask cost for candidates nobody will read.
MAX_RESULTS = 5


@dataclass(frozen=True)
class Place:
    """Keep coordinates internal. Optional metadata can be absent because Google omits
    unavailable fields.
    """

    place_id: str
    name: str
    address: str
    lat: float
    lng: float
    rating: float | None = None
    price_level: str = ""
    open_now: bool | None = None

    def dining(self) -> dict[str, Any]:
        """The typed dining fields present, as a bounded dict. Empty when the
        place carries none — a stop or a street corner."""
        out: dict[str, Any] = {}
        if self.rating is not None:
            out["rating"] = self.rating
        if self.price_level:
            out["price_level"] = self.price_level
        if self.open_now is not None:
            out["open_now"] = self.open_now
        return out


@dataclass(frozen=True)
class PlaceResolution:
    """Distinguish one match, ambiguity, no results and failed lookup so an outage cannot
    masquerade as absence.
    """

    status: str
    asked: str = ""
    place: Place | None = None
    could_be: tuple[str, ...] = ()


class PlaceResolver:
    """Search afresh because each name needs a distinct query and there is no static dataset to
    cache.
    """

    def __init__(
        self,
        *,
        api_key: OutsideKey,
        search_url: str = PLACES_SEARCH_URL,
        timeout_seconds: float,
        region_code: str = "",
        language_code: str = "",
    ) -> None:
        self._api_key = api_key
        self._search_url = search_url
        self._timeout_seconds = timeout_seconds
        self._region_code = region_code
        self._language_code = language_code

    async def resolve(self, query: str) -> PlaceResolution:
        """Bias by local region and language because distant landmarks can share a name."""
        text = str(query or "").strip()
        if not text:
            return PlaceResolution(status="not_found", asked=text)
        try:
            key = await key_now(self._api_key)
        except NoOutsideKeyError:
            return PlaceResolution(status="unavailable", asked=text)
        payload = await post_json(
            self._search_url,
            api_key=key,
            field_mask=PLACES_FIELD_MASK,
            body={
                "textQuery": text,
                **bias(self._region_code, self._language_code),
                "maxResultCount": MAX_RESULTS,
            },
            timeout_seconds=self._timeout_seconds,
        )
        if payload is None:
            return PlaceResolution(status="unavailable", asked=text)
        places = parse_places(payload)
        if not places:
            # A readable 200 with no results — Google searched and found
            # nothing. Distinct from `unavailable`: the query was answered.
            return PlaceResolution(status="not_found", asked=text)
        return _resolve_from(text, places)


def bias(region_code: str, language_code: str) -> dict[str, str]:
    """Google's `regionCode`/`languageCode` request fields, each sent only when configured."""
    return {key: value for key, value in (("regionCode", region_code),
                                          ("languageCode", language_code)) if value}


def parse_places(payload: Any) -> tuple[Place, ...]:
    """The Text Search envelope -> Places. NEVER raises; a row that does not
    parse (no coordinate) is dropped rather than costing the whole result."""
    rows = payload.get("places") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return ()
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        location = row.get("location")
        if not isinstance(location, dict):
            continue
        position = _coordinates(location.get("latitude"), location.get("longitude"))
        if position is None:
            continue
        display = row.get("displayName")
        name = display.get("text") if isinstance(display, dict) else ""
        opening = row.get("currentOpeningHours")
        open_now = opening.get("openNow") if isinstance(opening, dict) else None
        rating = row.get("rating")
        out.append(Place(
            place_id=str(row.get("id") or ""),
            name=str(name or "").strip(),
            address=str(row.get("formattedAddress") or "").strip(),
            lat=position[0], lng=position[1],
            rating=float(rating) if isinstance(rating, (int, float)) else None,
            price_level=str(row.get("priceLevel") or "").strip(),
            open_now=open_now if isinstance(open_now, bool) else None,
        ))
    return tuple(out)


def _resolve_from(query: str, places: tuple[Place, ...]) -> PlaceResolution:
    """Allow one distant alternative because a ranked landmark can have a namesake."""
    top = places[0]
    far = [
        p for p in places[1:]
        if _metres(top, p) > SAME_PLACE_RADIUS_M and _distinct_name(top, p)
    ]
    distinct_far = {p.name.casefold().strip() for p in far if p.name}
    if len(distinct_far) >= MIN_AMBIGUOUS_OTHERS:
        names = _distinct_names((top, *far), query)
        return PlaceResolution(
            status="ambiguous", asked=query, could_be=names[:MAX_CANDIDATES],
        )
    return PlaceResolution(status="ok", asked=query, place=top)


def _distinct_name(a: Place, b: Place) -> bool:
    """Collapse equal display names because one site can have several entrances."""
    return a.name.casefold().strip() != b.name.casefold().strip()


def _distinct_names(places: tuple[Place, ...], query: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for place in places:
        label = place.name or place.address or query
        seen.setdefault(label, None)
    return tuple(seen)


def _metres(a: Place, b: Place) -> float:
    """Use planar distance because Hong Kong spans only half a degree."""
    dy = (b.lat - a.lat) * 111_320.0
    dx = (b.lng - a.lng) * 111_320.0 * math.cos(math.radians(a.lat))
    return math.hypot(dx, dy)


def _coordinates(lat: Any, lng: Any) -> tuple[float, float] | None:
    try:
        return float(lat), float(lng)
    except (TypeError, ValueError):
        return None
