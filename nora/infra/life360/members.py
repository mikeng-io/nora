"""Check sharing-off and disconnection before freshness because Life360 may still supply an old
position. Treating it as stale would hide the member's reported state.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from nora.domain.presence import WireState

log = logging.getLogger("nora.presence.life360")

# Allow fifteen minutes before marking a report stale because a stationary phone can hold one
# fix for several minutes.
STALE_AFTER_SECONDS = 15 * 60

# Life360's own `location.speed` is metres/second; converted to km/h here, once,
# at the wire boundary, so nothing downstream re-derives units.
_M_S_TO_KMH = 3.6

# A GPS speed glitch, not a real reading, above this — generous enough to cover
# HK's own cross-border high-speed rail (~350 km/h) without ever passing
# through a fabricated-looking number like a bad fix's instantaneous jump.
_MAX_PLAUSIBLE_KMH = 400.0


@dataclass(frozen=True)
class Member:
    """Only live and stale states supply fix fields. None prevents a missing location from
    becoming a recorded fix.
    """

    life360_id: str
    wire_state: WireState
    ts_ms: int | None = None
    lat: float | None = None
    lng: float | None = None
    accuracy_m: float | None = None
    is_driving: bool | None = None
    battery: float | None = None
    address: str | None = None
    speed_kmh: float | None = None
    arrived_ms: int | None = None

    @property
    def has_fix(self) -> bool:
        """Whether this member carries a position worth recording — true exactly
        when it is `live`/`stale` and both coordinates parsed."""
        return self.lat is not None and self.lng is not None and self.ts_ms is not None


def parse_members(body: object, *, now_ms: int) -> list[Member]:
    """Preserve readable members despite malformed entries. A wholly unreadable response follows
    the collector's empty-circle alarm path.
    """
    if not isinstance(body, dict):
        return []
    raw_members = body.get("members")
    if not isinstance(raw_members, list):
        return []
    out: list[Member] = []
    for raw in raw_members:
        if isinstance(raw, dict):
            out.append(_parse_one(raw, now_ms=now_ms))
    return out


def _parse_one(raw: dict[str, object], *, now_ms: int) -> Member:
    member_id = str(raw.get("id", ""))
    features = raw.get("features") if isinstance(raw.get("features"), dict) else {}
    issues = raw.get("issues") if isinstance(raw.get("issues"), dict) else {}
    location = raw.get("location") if isinstance(raw.get("location"), dict) else None

    # Sharing off and disconnected are the member's OWN reported condition and
    # are decided before freshness — a member sharing nothing may still carry a
    # stale last location that must not read as `stale`.
    if _flag(features, "shareLocation") is False:
        return Member(life360_id=member_id, wire_state=WireState.SHARING_OFF)
    if _flag(issues, "disconnected") is True:
        return Member(life360_id=member_id, wire_state=WireState.DISCONNECTED)
    if not isinstance(location, dict):
        return Member(life360_id=member_id, wire_state=WireState.NO_FIX)

    ts_ms = _wire_ms(location, "timestamp")
    lat = _to_float(location.get("latitude"))
    lng = _to_float(location.get("longitude"))
    if ts_ms is None or lat is None or lng is None:
        # Sharing on, but no usable coordinate/timestamp yet.
        return Member(life360_id=member_id, wire_state=WireState.NO_FIX)

    age_seconds = max(0, (now_ms - ts_ms) // 1000)
    state = WireState.STALE if age_seconds > STALE_AFTER_SECONDS else WireState.LIVE
    return Member(
        life360_id=member_id,
        wire_state=state,
        ts_ms=ts_ms,
        lat=lat,
        lng=lng,
        accuracy_m=_to_float(location.get("accuracy")),
        is_driving=_flag(location, "isDriving"),
        battery=_to_float(location.get("battery")),
        address=_address(location),
        speed_kmh=_speed_kmh(location),
        arrived_ms=_arrived_ms(location, now_ms=now_ms),
    )


def _wire_ms(location: dict[str, object], key: str) -> int | None:
    """Convert wire seconds to milliseconds so fixes and messages share a clock."""
    try:
        return int(float(str(location.get(key))) * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def _arrived_ms(location: dict[str, object], *, now_ms: int) -> int | None:
    """When the member came to where they are; the wire says 0 or nothing where it does not know."""
    arrived = _wire_ms(location, "since")
    return arrived if arrived is not None and 0 < arrived <= now_ms else None


def _flag(obj: object, key: str) -> bool | None:
    """A Life360 `"1"`/`"0"` (or 1/0) flag as a bool, or None when absent."""
    if not isinstance(obj, dict) or key not in obj:
        return None
    value = str(obj.get(key)).strip()
    if value in ("1", "true", "True"):
        return True
    if value in ("0", "false", "False", ""):
        return False
    return None


def _to_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _speed_kmh(location: dict[str, object]) -> float | None:
    """Treat -1 as unknown speed because the provider could not establish motion."""
    raw = _to_float(location.get("speed"))
    if raw is None or not math.isfinite(raw) or raw < 0:
        return None
    kmh = raw * _M_S_TO_KMH
    return kmh if kmh <= _MAX_PLAUSIBLE_KMH else None


def _address(location: dict[str, object]) -> str | None:
    parts = [
        str(location[k])
        for k in ("address1", "address2")
        if location.get(k) not in (None, "")
    ]
    return ", ".join(parts) if parts else None
