"""Scope portal maps by the signed-in viewer's circles because room disclosure rules apply to
conversations. No circles means an empty map. With presence disabled or unconfigured, return an
empty list or 404 because there is no data source to display."""

from __future__ import annotations

import time
from typing import Any

from nora.agent.whereis import Circle, PresenceReader
from nora.domain.presence import PresenceFix, haversine_distance_m

# Collapse GPS jitter relative to the last emitted point. Keep the map radius smaller than the
# threshold for claiming movement in speech.
_STAY_POINT_RADIUS_M = 10.0

# Cap hours and rows to protect the shared audit pool from full-history requests. Thirty days
# exceeds the interface's seven-day window.
_MAX_HISTORY_HOURS = 24 * 30
_MAX_HISTORY_POINTS = 5000


def _fix_to_dict(fix: PresenceFix, *, now_ms: int) -> dict[str, Any]:
    return {
        "lat": fix.lat,
        "lng": fix.lng,
        "ts": fix.ts,
        "ageSeconds": max(0, (now_ms - fix.ts) // 1000),
        "wireState": fix.wire_state.value,
        **({"batteryPercent": fix.battery} if fix.battery is not None else {}),
        **({"isDriving": fix.is_driving} if fix.is_driving is not None else {}),
        **({"speedKmh": fix.speed_kmh} if fix.speed_kmh is not None else {}),
        **({"address": fix.address} if fix.address else {}),
    }


async def build_presence_payload(
    *, presence: PresenceReader | None, circles: tuple[Circle, ...],
) -> list[dict[str, Any]]:
    """Skip unmapped accounts without names. Deduplicate by person and take the newest fix across
    all circles because the collector may write to any of them."""
    if presence is None:
        return []
    now_ms = int(time.time() * 1000)
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for circle in circles:
        for ref in circle.people:
            if ref.person_id in seen:
                continue
            seen.add(ref.person_id)
            fix = await _latest_fix_across(presence, circles, ref.person_id)
            out.append(
                {
                    "personId": ref.person_id,
                    "displayName": ref.name,
                    "current": _fix_to_dict(fix, now_ms=now_ms) if fix is not None else None,
                }
            )
    return out


def _circles_for(circles: tuple[Circle, ...], person_id: str) -> list[Circle]:
    return [c for c in circles if person_id in c.person_ids]


async def _latest_fix_across(
    presence: PresenceReader, circles: tuple[Circle, ...], person_id: str,
) -> PresenceFix | None:
    """Search every circle because the first may lack the latest fix."""
    candidates = [
        fix
        for circle in _circles_for(circles, person_id)
        if (fix := await presence.latest_fix(circle_id=circle.circle_id, person_id=person_id))
        is not None
    ]
    return max(candidates, key=lambda f: f.ts) if candidates else None


def _snap_stay_points(fixes: list[PresenceFix]) -> list[dict[str, Any]]:
    """Suppress jitter against the last emitted vertex in oldest-first order."""
    out: list[dict[str, Any]] = []
    anchor: PresenceFix | None = None
    for fix in fixes:
        if (
            anchor is not None
            and haversine_distance_m(anchor.lat, anchor.lng, fix.lat, fix.lng)
            <= _STAY_POINT_RADIUS_M
        ):
            continue
        anchor = fix
        out.append({"lat": fix.lat, "lng": fix.lng, "ts": fix.ts})
    return out


async def build_presence_places_payload(
    *, presence: PresenceReader | None, circles: tuple[Circle, ...],
    units: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Deduplicate saved places by name across circles to avoid repeating household markers. Keep
    chosen landmarks distinct from observed person fixes."""
    if presence is None:
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for circle in circles:
        for unit in units:
            for place in await presence.places_for(circle_id=circle.circle_id, unit=unit):
                if place.name in seen:
                    continue
                seen.add(place.name)
                out.append({"name": place.name, "lat": place.lat, "lng": place.lng})
    return out


async def build_presence_history_payload(
    *, presence: PresenceReader | None, circles: tuple[Circle, ...],
    person_id: str, hours: int,
) -> dict[str, Any] | None:
    """Return None for nonmembers and empty points for members without fixes. Enforce the upper
    bound here because routes only check positivity. Merge all circles oldest first before
    snapping because fixes can span circles."""
    matching_circles = _circles_for(circles, person_id)
    if not matching_circles:
        return None
    hours = min(hours, _MAX_HISTORY_HOURS)
    now_ms = int(time.time() * 1000)
    since_ms = now_ms - hours * 3_600_000
    fixes: list[PresenceFix] = []
    if presence is not None:
        for circle in matching_circles:
            fixes.extend(
                await presence.window(
                    circle_id=circle.circle_id, person_id=person_id,
                    since_ts=since_ms, until_ts=now_ms,
                )
            )
        fixes.sort(key=lambda f: f.ts)
    return {
        "hours": hours,
        "from": since_ms,
        "to": now_ms,
        "points": _snap_stay_points(fixes[-_MAX_HISTORY_POINTS:]),
    }
