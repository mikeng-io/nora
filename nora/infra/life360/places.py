"""Parse saved places from string-valued coordinates and radii. Flag partial coverage even when
only one entry is unreadable.
"""

from __future__ import annotations

import logging
import math

from nora.domain.presence import SavedPlace

log = logging.getLogger("nora.life360.places")

__all__ = ["parse_places"]


def parse_places(
    body: object, *, circle_id: str, now_ms: int,
) -> tuple[list[SavedPlace], bool]:
    """Type the places for the requested circle and report partial coverage."""
    if not isinstance(body, dict) or not isinstance(body.get("places"), list):
        return [], True
    out: list[SavedPlace] = []
    seen: set[str] = set()
    partial = False
    for raw in body["places"]:
        if not isinstance(raw, dict):
            partial = True
            continue
        place_id = str(raw.get("id") or "").strip()
        name = str(raw.get("name") or "").strip()
        lat = _to_float(raw.get("latitude"))
        lng = _to_float(raw.get("longitude"))
        if not place_id or not name or lat is None or lng is None:
            partial = True
            log.debug("skipping unparseable place (id=%r present=%s)",
                      bool(place_id), lat is not None and lng is not None)
            continue
        if place_id in seen:
            continue
        seen.add(place_id)
        out.append(
            SavedPlace(
                circle_id=circle_id,
                place_id=place_id,
                name=name,
                lat=lat,
                lng=lng,
                address=_address(raw),
                radius_m=_to_float(raw.get("radius")),
                updated_ms=now_ms,
            )
        )
    return out, partial


def _address(place: dict[str, object]) -> str | None:
    """Join the address lines given, in the provider's order; None when there are none."""
    parts = [str(place[k]).strip() for k in ("address", "address1", "address2")
             if str(place.get(k) or "").strip()]
    if not parts:
        return None
    return ", ".join(parts)


def _to_float(value: object) -> float | None:
    """Reject nonfinite radii because infinity would place every fix inside the landmark."""
    try:
        parsed = float(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None
