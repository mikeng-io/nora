"""Derive stays, trips and places from ordered fixes. Use capped dwell throughout
because counting fixes would overweight periods of frequent reporting."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Literal
from zoneinfo import ZoneInfo

from nora.domain.presence import haversine_distance_m

__all__ = [
    "CHUNK_GAP_MS",
    "DWELL_CAP_MS",
    "TAG_MERGE_RADIUS_M",
    "DerivedPlace",
    "LabelResult",
    "PlannedPlace",
    "RawFix",
    "SegmentationResult",
    "Stay",
    "TaggedPlace",
    "Trip",
    "best_corridor_match",
    "circular_mean_minute",
    "cluster_places",
    "cluster_trips",
    "collapse_duplicate_fixes",
    "derive_speed_kmh",
    "dwell_ms",
    "dwell_weighted_centroid",
    "edit_distance",
    "extract_trips",
    "hour_of_week",
    "hour_of_week_bins",
    "label_place",
    "mode_address",
    "plan_places",
    "robust_z_score",
    "segment_stays",
    "trailing_fix_is_settled",
]

# Life360 can report a resting device only every 1800 s. Allow slack before closing an
# open stay, since polling more often cannot produce new fixes. Within-stay gaps run p90
# 1,805 s and p99 1,828 s: re-measure before moving it.
DWELL_CAP_MS = 1_900_000

# Split visits at 12 h gaps. The shorter dwell cap limits credit per fix but would
# fragment all-day stays with sparse resting reports.
CHUNK_GAP_MS = 12 * 3_600_000

_MINUTES_PER_DAY = 1440.0


def circular_mean_minute(minutes: list[float]) -> float:
    """Average a nonempty set of local minutes on a circle so times either side of
    midnight average to midnight."""
    angles = [m / _MINUTES_PER_DAY * 2 * math.pi for m in minutes]
    sin_sum = sum(math.sin(a) for a in angles)
    cos_sum = sum(math.cos(a) for a in angles)
    mean_angle = math.atan2(sin_sum, cos_sum)
    if mean_angle < 0:
        mean_angle += 2 * math.pi
    return mean_angle / (2 * math.pi) * _MINUTES_PER_DAY


# The MAD-to-std-dev consistency constant for a normal distribution (1 / Phi^-1(3/4)) — the standard
# correction so a MAD-based z-score is on the same scale as a familiar standard-deviation-based one.
_MAD_CONSISTENCY_CONSTANT = 1.4826


def robust_z_score(
    value: float, history: list[float], *, min_samples: int,
    min_mad: float = 0.0,
) -> float | None:
    """Score against median and MAD to resist outliers. Return None for insufficient
    history or zero MAD. Floor small spreads at meaningful resolution so sampling
    jitter cannot dominate."""
    if len(history) < min_samples:
        return None
    sorted_h = sorted(history)
    n = len(sorted_h)
    median = (
        sorted_h[n // 2] if n % 2
        else (sorted_h[n // 2 - 1] + sorted_h[n // 2]) / 2
    )
    deviations = sorted(abs(x - median) for x in history)
    mad = (
        deviations[n // 2] if n % 2
        else (deviations[n // 2 - 1] + deviations[n // 2]) / 2
    )
    mad = max(mad, min_mad)
    if mad == 0:
        return None
    return (value - median) / (_MAD_CONSISTENCY_CONSTANT * mad)


def dwell_ms(ts: int, next_ts: int | None, cap_ms: int = DWELL_CAP_MS) -> int:
    """Cap credited milliseconds across gaps. Without a subsequent fix, credit zero
    to avoid inflating the last position in a batch."""
    if next_ts is None:
        return 0
    return min(next_ts - ts, cap_ms)


def derive_speed_kmh(a: RawFix, b: RawFix) -> float | None:
    """Derive km/h from positions because Life360 often omits speed. Nonpositive
    elapsed time has no defined speed."""
    dt_ms = b.ts - a.ts
    if dt_ms <= 0:
        return None
    distance_m = haversine_distance_m(a.lat, a.lng, b.lat, b.lng)
    dt_hours = dt_ms / 3_600_000.0
    return distance_m / 1000 / dt_hours


def edit_distance(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    """Levenshtein distance over road sequences tolerates missed or extra fixes."""
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, start=1):
        curr = [i] + [0] * len(b)
        for j, y in enumerate(b, start=1):
            cost = 0 if x == y else 1
            curr[j] = min(
                prev[j] + 1,        # deletion
                curr[j - 1] + 1,    # insertion
                prev[j - 1] + cost, # substitution / match
            )
        prev = curr
    return prev[-1]


def best_corridor_match(
    candidates: Iterable[tuple[int, tuple[str, ...]]], *,
    sequence: tuple[str, ...], max_edit_distance: int,
) -> tuple[int, tuple[str, ...]] | None:
    """Return the nearest corridor within the distance bound. Break ties by lowest
    ID so both stores agree regardless of iteration order."""
    best: tuple[int, int, tuple[str, ...]] | None = None  # (dist, id, seq)
    for cid, candidate in candidates:
        dist = edit_distance(sequence, candidate)
        if dist > max_edit_distance:
            continue
        if best is None or (dist, cid) < (best[0], best[1]):
            best = (dist, cid, candidate)
    return None if best is None else (best[1], best[2])


@dataclass(frozen=True)
class RawFix:
    """A fix admitted by the store's accuracy and device filters, in timestamp
    order."""

    id: int
    ts: int
    lat: float
    lng: float
    # Keep the provider's own road label for corridor matching.
    address: str | None = None
    # Missing driving data requires a quiet interval. Only an explicit stop settles immediately.
    is_driving: bool | None = None


@dataclass(frozen=True)
class Stay:
    """A closed group within the radius of its running centroid for at least the
    minimum dwell."""

    subject_id: str
    person_id: str
    circle_id: str
    started_ts: int
    ended_ts: int
    lat: float
    lng: float
    radius_m: float
    fix_count: int
    # Preserve the most frequent address before the watermark moves past the source fixes.
    address: str | None = None
    # Link to the derived place only once its geometry is known. None is both «not yet
    # checked» and «outside every place»: a later place may still contain this stay.
    place_id: int | None = None


@dataclass(frozen=True)
class Trip:
    """A movement span outside qualifying stays."""

    subject_id: str
    person_id: str
    circle_id: str
    started_ts: int
    ended_ts: int
    distance_m: float
    avg_speed_kmh: float
    fix_count: int
    corridor: tuple[str, ...]
    corridor_id: int | None = None


def _trip_from_group(
    group: list[RawFix], *, subject_id: str, person_id: str, circle_id: str,
) -> Trip:
    distance_m = 0.0
    speeds: list[float] = []
    for a, b in pairwise(group):
        distance_m += haversine_distance_m(a.lat, a.lng, b.lat, b.lng)
        speed = derive_speed_kmh(a, b)
        if speed is not None:
            speeds.append(speed)
    duration_hours = (group[-1].ts - group[0].ts) / 3_600_000.0
    avg_speed = (
        distance_m / 1000 / duration_hours if duration_hours > 0
        else (sum(speeds) / len(speeds) if speeds else 0.0)
    )
    corridor: list[str] = []
    for f in group:
        if f.address is None:
            continue
        if not corridor or corridor[-1] != f.address:
            corridor.append(f.address)
    return Trip(
        subject_id=subject_id, person_id=person_id, circle_id=circle_id,
        started_ts=group[0].ts, ended_ts=group[-1].ts,
        distance_m=distance_m, avg_speed_kmh=avg_speed,
        fix_count=len(group), corridor=tuple(corridor),
    )


def trailing_fix_is_settled(
    last: RawFix, *, now_ms: int, settled_seconds: float
) -> bool:
    """An explicit stop settles immediately. A driving flag keeps the group open.
    Only an absent flag uses quiet time. Stay qualification also needs a separate
    dwell check."""
    if last.is_driving is True:
        return False
    if last.is_driving is None:
        return (now_ms - last.ts) / 1000 >= settled_seconds
    return True


def extract_trips(
    fixes: list[RawFix], closed_stays: list[Stay], *, subject_id: str,
    person_id: str, circle_id: str, min_trip_fixes: int,
    open_stay_started_ts: int | None,
    now_ms: int | None = None,
    settled_seconds: float | None = None,
    max_trip_duration_seconds: float | None = None,
) -> tuple[list[Trip], list[RawFix]]:
    """Exclude closed stays and the open stay tail from the same batch. Drop short
    noise runs and return undecided fixes separately so the watermark cannot skip
    them. Bound stuck driving by fix span."""
    if not fixes:
        return [], []
    in_stay_ranges = [(s.started_ts, s.ended_ts) for s in closed_stays]

    def _in_a_stay(ts: int) -> bool:
        return any(start <= ts <= end for start, end in in_stay_ranges)

    trips: list[Trip] = []
    buffer: list[RawFix] = []
    for f in fixes:
        if open_stay_started_ts is not None and f.ts >= open_stay_started_ts:
            break
        if _in_a_stay(f.ts):
            if len(buffer) >= min_trip_fixes:
                trips.append(_trip_from_group(
                    buffer, subject_id=subject_id, person_id=person_id,
                    circle_id=circle_id,
                ))
            buffer = []
            continue
        buffer.append(f)

    held_back: list[RawFix] = []
    if buffer:
        settled = True
        if open_stay_started_ts is None and now_ms is not None:
            span_s = (buffer[-1].ts - buffer[0].ts) / 1000
            forced = (
                max_trip_duration_seconds is not None
                and span_s >= max_trip_duration_seconds
            )
            if not forced:
                settled = trailing_fix_is_settled(
                    buffer[-1], now_ms=now_ms,
                    # Treating an omitted quiet interval as zero would immediately
                    # settle an unknown driving state.
                    settled_seconds=(
                        settled_seconds if settled_seconds is not None
                        else float("inf")
                    ),
                )
        if settled:
            if len(buffer) >= min_trip_fixes:
                trips.append(_trip_from_group(
                    buffer, subject_id=subject_id, person_id=person_id,
                    circle_id=circle_id,
                ))
        else:
            held_back = buffer
    return trips, held_back


def _trip_neighbors(i: int, trips: list[Trip], max_edit_distance: int) -> list[int]:
    return [
        j for j in range(len(trips))
        if j != i and edit_distance(trips[i].corridor, trips[j].corridor) <= max_edit_distance
    ]


def cluster_trips(
    trips: list[Trip], *, max_edit_distance: int, min_samples: int
) -> list[list[Trip]]:
    """Cluster trips by edit distance with DBSCAN. Exclude empty corridors first
    because they match any sufficiently short route."""
    n = len(trips)
    labels: list[int | None] = [None] * n  # None = unvisited; -1 = noise
    cluster_id = 0

    for i in range(n):
        if labels[i] is not None:
            continue
        neighbors = _trip_neighbors(i, trips, max_edit_distance)
        if len(neighbors) + 1 < min_samples:
            labels[i] = -1
            continue
        labels[i] = cluster_id
        seeds = list(neighbors)
        while seeds:
            j = seeds.pop()
            if labels[j] == -1:
                labels[j] = cluster_id  # a noise point reachable from a core point
            if labels[j] is not None:
                continue
            labels[j] = cluster_id
            j_neighbors = _trip_neighbors(j, trips, max_edit_distance)
            if len(j_neighbors) + 1 >= min_samples:
                seeds.extend(j_neighbors)
        cluster_id += 1

    clusters: dict[int, list[Trip]] = {}
    for i, label in enumerate(labels):
        if label is not None and label >= 0:
            clusters.setdefault(label, []).append(trips[i])
    return list(clusters.values())


@dataclass(frozen=True)
class SegmentationResult:
    """Closed stays have a confirmed boundary. Preserve the undecided tail for the
    next batch."""

    closed: tuple[Stay, ...]
    open_stay: Stay | None


def _dwell_weighted_centroid(
    fixes: list[RawFix], dwells: list[int]
) -> tuple[float, float]:
    # A nonempty list can contain only zero dwells, requiring equal weights.
    weights = dwells if any(dwells) else [1] * len(fixes)
    total = sum(weights) or 1
    # A left fold, not sum(): float sum() is compensated since Python 3.12, and
    # segment_stays' running sums must reach this value bit-for-bit.
    lat_sum = 0.0
    lng_sum = 0.0
    for f, w in zip(fixes, weights, strict=True):
        lat_sum += f.lat * w
        lng_sum += f.lng * w
    return lat_sum / total, lng_sum / total


def _max_radius_m(fixes: list[RawFix], lat: float, lng: float) -> float:
    if not fixes:
        return 0.0
    return max(haversine_distance_m(f.lat, f.lng, lat, lng) for f in fixes)


def mode_address(values: Iterable[str | None]) -> str | None:
    """Return the most common available address, preferring the earliest on ties. No
    evidence yields None."""
    counts: dict[str, int] = {}
    for value in values:
        if value is None:
            continue
        counts[value] = counts.get(value, 0) + 1
    if not counts:
        return None
    # Insertion order and max's first-match rule preserve the earliest tied address.
    return max(counts, key=lambda v: counts[v])


def _close(
    group: list[RawFix], dwells: list[int], *,
    subject_id: str, person_id: str, circle_id: str, min_dwell_ms: int,
    wander: list[RawFix] | None = None,
) -> Stay | None:
    """Require minimum dwell before accepting a closed group as a stay."""
    if not group:
        return None
    wander = wander or []
    ended_ts = max([group[-1].ts, *(f.ts for f in wander)])
    # Measured within the group's own fixes, never into the next: a lone fix would clear it.
    total_dwell = ended_ts - group[0].ts
    if total_dwell < min_dwell_ms:
        return None
    lat, lng = _dwell_weighted_centroid(group, [*dwells, 0])
    return Stay(
        subject_id=subject_id, person_id=person_id, circle_id=circle_id,
        started_ts=group[0].ts, ended_ts=ended_ts,
        lat=lat, lng=lng, radius_m=_max_radius_m(group, lat, lng),
        fix_count=len(group) + len(wander),
        # Save the modal address now because the watermark will exclude these fixes.
        address=mode_address(f.address for f in group),
    )


def collapse_duplicate_fixes(fixes: list[RawFix]) -> list[RawFix]:
    """Keep the lowest row ID for each timestamp and position, preserving order.
    Overlapping Life360 circles can report the same fix twice."""
    kept: dict[tuple[int, float, float], RawFix] = {}
    for f in fixes:
        key = (f.ts, f.lat, f.lng)
        if key not in kept or f.id < kept[key].id:
            kept[key] = f
    seen: set[tuple[int, float, float]] = set()
    out: list[RawFix] = []
    for f in fixes:
        key = (f.ts, f.lat, f.lng)
        if key in seen:
            continue
        seen.add(key)
        out.append(kept[key])
    return out


# Fall back to an exact scan within one millimetre of the bound to absorb haversine rounding.
_FIT_MARGIN_M = 1e-3


class _RunningGroup:
    """Track final dwell weights except for the newest fix, which needs a successor.
    Use the triangle inequality to avoid rescanning only when it proves every
    member still fits."""

    __slots__ = (
        "lat_sum", "lng_sum", "members", "radius_m", "ref", "ref_r", "w_sum",
        "weighted", "weights",
    )

    def __init__(self, first: RawFix, *, radius_m: float) -> None:
        self.members: list[RawFix] = [first]
        self.weights: list[int] = []
        self.lat_sum = 0.0
        self.lng_sum = 0.0
        self.w_sum = 0
        #: `any(weights)`: a zero sum is not the same thing when a weight is
        #: negative (a caller that broke the ts-ascending contract).
        self.weighted = False
        self.radius_m = radius_m
        self.ref: tuple[float, float] | None = None
        self.ref_r = 0.0

    def centroid(self) -> tuple[float, float]:
        """`_dwell_weighted_centroid(members, [*weights, 0])`."""
        if not self.weighted:
            return _dwell_weighted_centroid(self.members, [*self.weights, 0])
        last = self.members[-1]
        total = self.w_sum or 1
        return (
            (self.lat_sum + last.lat * 0) / total,
            (self.lng_sum + last.lng * 0) / total,
        )

    def _centroid_with(self, candidate: RawFix, into: int) -> tuple[float, float]:
        if not self.weighted and into == 0:
            return _dwell_weighted_centroid(
                [*self.members, candidate], [*self.weights, into, 0],
            )
        last = self.members[-1]
        total = (self.w_sum + into) or 1
        lat = (self.lat_sum + last.lat * into) + candidate.lat * 0
        lng = (self.lng_sum + last.lng * into) + candidate.lng * 0
        return lat / total, lng / total

    def fits(self, candidate: RawFix, into: int) -> bool:
        c_lat, c_lng = self._centroid_with(candidate, into)
        own = haversine_distance_m(candidate.lat, candidate.lng, c_lat, c_lng)
        if own > self.radius_m:
            return False
        if self.ref is not None:
            shift = haversine_distance_m(self.ref[0], self.ref[1], c_lat, c_lng)
            if self.ref_r + shift <= self.radius_m - _FIT_MARGIN_M:
                return True
        worst = max(haversine_distance_m(f.lat, f.lng, c_lat, c_lng) for f in self.members)
        self.ref = (c_lat, c_lng)
        self.ref_r = worst
        return max(worst, own) <= self.radius_m

    def accept(self, candidate: RawFix, into: int) -> None:
        last = self.members[-1]
        self.lat_sum = self.lat_sum + last.lat * into
        self.lng_sum = self.lng_sum + last.lng * into
        self.w_sum += into
        self.weighted = self.weighted or into != 0
        self.weights.append(into)
        self.members.append(candidate)
        if self.ref is not None:
            self.ref_r = max(
                self.ref_r,
                haversine_distance_m(candidate.lat, candidate.lng, self.ref[0], self.ref[1]),
            )


def segment_stays(
    fixes: list[RawFix], *, subject_id: str, person_id: str, circle_id: str,
    radius_m: float, min_dwell_ms: int, wander_radius_m: float | None = None,
) -> SegmentationResult:
    """Segment ordered fixes by dwell and maximum distance from the running
    centroid. Leave an unconfirmed departure open until another fix resolves it.
    Fixes arrive ts-ascending and pre-filtered by the store (accuracy_m <= 100, live)."""
    if not fixes:
        return SegmentationResult(closed=(), open_stay=None)

    closed: list[Stay] = []
    group = _RunningGroup(fixes[0], radius_m=radius_m)
    wander: list[RawFix] = []

    def _wanders(candidate: RawFix) -> bool:
        # Require an established non-driving stop before allowing wander so a single
        # arrival fix cannot anchor a stay.
        if (
            wander_radius_m is None or candidate.is_driving is True
            or len(group.members) < 2 or group.members[0].is_driving is True
        ):
            return False
        c_lat, c_lng = group.centroid()
        return haversine_distance_m(c_lat, c_lng, candidate.lat, candidate.lng) <= wander_radius_m

    i = 1
    while i < len(fixes):
        candidate = fixes[i]
        into = dwell_ms(group.members[-1].ts, candidate.ts)
        if group.fits(candidate, into):
            group.accept(candidate, into)
            i += 1
            continue
        if _wanders(candidate):
            wander.append(candidate)
            i += 1
            continue
        # Skip a lone outlier without moving the centroid only if the next fix returns
        # within the dwell cap. Two outliers or a long gap indicate departure.
        if i + 1 < len(fixes):
            after = fixes[i + 1]
            bridge = dwell_ms(group.members[-1].ts, after.ts)
            # Each gap is bounded on its own: bounding the two together by one
            # DWELL_CAP_MS would make the rule dead at any resting cadence
            # slower than ~16 min, i.e. at rest, exactly where spikes are.
            if (
                candidate.ts - fixes[i - 1].ts <= DWELL_CAP_MS
                and after.ts - candidate.ts <= DWELL_CAP_MS
                and group.fits(after, bridge)
            ):
                group.accept(after, bridge)
                i += 2
                continue
        elif len(group.members) > 1:
            # A final outlier may still be a spike. Wait for the next fix.
            break
        # Start the next group at the breaking fix so neither stay counts it twice.
        stay = _close(
            group.members, list(group.weights), subject_id=subject_id,
            person_id=person_id, circle_id=circle_id, min_dwell_ms=min_dwell_ms,
            wander=wander,
        )
        if stay is not None:
            closed.append(stay)
        group = _RunningGroup(candidate, radius_m=radius_m)
        wander = []
        i += 1

    # Whatever remains in `group` never saw a breaking fix within this window — it is the open stay,
    # not a closed one (the rollup's fold decides closeability on its logical clock).
    members = group.members
    open_lat, open_lng = _dwell_weighted_centroid(members, [*group.weights, 0])
    open_stay = Stay(
        subject_id=subject_id, person_id=person_id, circle_id=circle_id,
        started_ts=members[0].ts,
        ended_ts=max([members[-1].ts, *(f.ts for f in wander)]),
        lat=open_lat, lng=open_lng,
        radius_m=_max_radius_m(members, open_lat, open_lng),
        fix_count=len(members) + len(wander),
        # Preserve the same address choice whether the next fix or the clock closes this stay.
        address=mode_address(f.address for f in members),
    )
    return SegmentationResult(closed=tuple(closed), open_stay=open_stay)


def _neighbors(i: int, stays: list[Stay], eps_m: float) -> list[int]:
    return [
        j for j in range(len(stays))
        if j != i
        and haversine_distance_m(stays[i].lat, stays[i].lng, stays[j].lat, stays[j].lng)
        <= eps_m
    ]


def cluster_places(
    stays: list[Stay], *, eps_m: float, min_samples: int
) -> list[list[Stay]]:
    """Cluster stay centroids by haversine distance with DBSCAN. Sparse points
    remain noise."""
    n = len(stays)
    labels: list[int | None] = [None] * n  # None = unvisited; -1 = noise
    cluster_id = 0

    for i in range(n):
        if labels[i] is not None:
            continue
        neighbors = _neighbors(i, stays, eps_m)
        if len(neighbors) + 1 < min_samples:
            labels[i] = -1
            continue
        labels[i] = cluster_id
        seeds = list(neighbors)
        while seeds:
            j = seeds.pop()
            if labels[j] == -1:
                labels[j] = cluster_id  # a noise point reachable from a core point
            if labels[j] is not None:
                continue
            labels[j] = cluster_id
            j_neighbors = _neighbors(j, stays, eps_m)
            if len(j_neighbors) + 1 >= min_samples:
                seeds.extend(j_neighbors)
        cluster_id += 1

    clusters: dict[int, list[Stay]] = {}
    for i, label in enumerate(labels):
        if label is not None and label >= 0:
            clusters.setdefault(label, []).append(stays[i])
    return list(clusters.values())


_NIGHT_START_HOUR = 1
_NIGHT_END_HOUR = 5
_WORK_START_HOUR = 9
_WORK_END_HOUR = 18
# A flat day step is safe only because Asia/Hong_Kong has no DST; a DST zone needs calendar steps.
_DAY_MS = 86_400_000

# A four-hour night window cannot cover half a long overnight stay with daytime presence.
_HOME_NIGHT_SHARE_MIN = 0.3

# All-day presence limits the night share to one sixth. Eight distinct nights allow
# sustained residence without accepting a short visit.
_HOME_MIN_NIGHTS_ABS = 8

# Require a workday of cumulative dwell because incidental daytime visits can have a high share.
_MIN_WORK_DWELL_MS = 8 * 3_600_000


@dataclass(frozen=True)
class LabelResult:
    """Retain the latest supporting local day so a home or work label can expire
    without fresh fixes."""

    kind: Literal["home", "work", "unlabeled"]
    confidence: float
    most_recent_support_ts: int | None


def _local_day_bounds_ms(ts: int, tz: ZoneInfo) -> tuple[int, datetime]:
    """Return local midnight in epoch milliseconds and as a calendar date for weekday checks."""
    dt = datetime.fromtimestamp(ts / 1000, tz=tz)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp() * 1000), midnight


def _overlap_ms(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def _windowed_dwell(
    stays: list[Stay], tz: ZoneInfo, start_hour: int, end_hour: int,
    *, weekdays_only: bool,
) -> tuple[int, set[int], int | None]:
    """Accumulate local-window overlap, distinct supporting days and latest support."""
    total = 0
    days: set[int] = set()
    latest_day: int | None = None
    for stay in stays:
        day_ms, midnight = _local_day_bounds_ms(stay.started_ts, tz)
        while day_ms <= stay.ended_ts:
            if not weekdays_only or midnight.weekday() < 5:
                window_start = day_ms + start_hour * 3_600_000
                window_end = day_ms + end_hour * 3_600_000
                overlap = _overlap_ms(
                    stay.started_ts, stay.ended_ts, window_start, window_end
                )
                if overlap > 0:
                    total += overlap
                    days.add(day_ms)
                    if latest_day is None or day_ms > latest_day:
                        latest_day = day_ms
            day_ms += _DAY_MS
            midnight += timedelta(days=1)
    return total, days, latest_day


def hour_of_week(ts: int, tz_name: str) -> int:
    """Return the local hour within the week, starting at zero on Monday at
    midnight. Local clock, never ts // 3_600_000 % 168: the epoch week starts on a
    Thursday and the zone is not UTC."""
    local = datetime.fromtimestamp(ts / 1000, tz=ZoneInfo(tz_name))
    return local.weekday() * 24 + local.hour


def hour_of_week_bins(started_ts: int, ended_ts: int, tz_name: str) -> dict[int, int]:
    """Split dwell across local hour boundaries so a long stay contributes to every
    occupied bucket, starting Monday at zero."""
    if ended_ts <= started_ts:
        return {}
    tz = ZoneInfo(tz_name)
    bins: dict[int, int] = {}
    cursor = started_ts
    while cursor < ended_ts:
        local = datetime.fromtimestamp(cursor / 1000, tz=tz)
        hour_start = local.replace(minute=0, second=0, microsecond=0)
        hour_start_ms = int(hour_start.timestamp() * 1000)
        hour_end_ms = hour_start_ms + 3_600_000
        bin_end = min(hour_end_ms, ended_ts)
        how = local.weekday() * 24 + local.hour
        bins[how] = bins.get(how, 0) + (bin_end - cursor)
        cursor = hour_end_ms
    return bins


def label_place(
    stays: list[Stay], *, now_ms: int, tz_name: str, min_nights: int,
    min_weekdays: int, label_freshness_days: int,
) -> LabelResult:
    """Label by time-weighted local overlap and recent support. Leave ambiguous or
    stale evidence unlabeled."""
    if not stays:
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)

    tz = ZoneInfo(tz_name)
    total_dwell = sum(s.ended_ts - s.started_ts for s in stays)
    if total_dwell <= 0:
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)

    night_dwell, night_days, latest_night = _windowed_dwell(
        stays, tz, _NIGHT_START_HOUR, _NIGHT_END_HOUR, weekdays_only=False
    )
    work_dwell, work_days, latest_work = _windowed_dwell(
        stays, tz, _WORK_START_HOUR, _WORK_END_HOUR, weekdays_only=True
    )
    night_share = night_dwell / total_dwell
    work_share = work_dwell / total_dwell
    distinct_days_observed = len({
        _local_day_bounds_ms(s.started_ts, tz)[0] for s in stays
    })
    confidence = min(1.0, (total_dwell / _DAY_MS) * distinct_days_observed / 100.0)

    is_home = (
        night_share >= _HOME_NIGHT_SHARE_MIN and len(night_days) >= min_nights
    ) or (
        # Absolute arm: WFH / stay-at-home subjects can
        # never clear the share floor (see `_HOME_MIN_NIGHTS_ABS`), so a
        # high distinct-night count is accepted as home evidence on its own.
        len(night_days) >= _HOME_MIN_NIGHTS_ABS
    )
    is_work = (
        work_share >= 0.5
        and night_share < 0.1
        and work_dwell >= _MIN_WORK_DWELL_MS
        and len(work_days) >= min_weekdays
    )
    if is_home and is_work:
        # A cluster cannot be both — carrying substantial dwell in BOTH
        # windows is exactly the ambiguous signal
        # fail-closed labelling exists to catch. Never pick one arbitrarily.
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)
    if is_home:
        support = latest_night
    elif is_work:
        support = latest_work
    else:
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)

    if support is None:
        # Either label requires a supporting day. Missing its date violates the overlap
        # calculation's contract.
        raise RuntimeError("label_place: is_home/is_work true but no supporting day found")
    freshness_ms = label_freshness_days * _DAY_MS
    if now_ms - support > freshness_ms:
        # The stale-label failure to avoid: evidence exists but is
        # too old relative to a `now_ms` that keeps moving with no new fixes.
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)

    return LabelResult(
        kind="home" if is_home else "work",
        confidence=confidence,
        most_recent_support_ts=support,
    )



# Two Life360 saved places closer than this describe one place (duplicates
# in two different circles split one residence's history near-evenly). The merge is deliberately
# NOT scoped per circle.
TAG_MERGE_RADIUS_M = 100.0


@dataclass(frozen=True)
class TaggedPlace:
    """One Life360 saved place (`presence_places`) — a HUMAN-named, stable-id
    registry entry. Trusted for identity and name, never for geometry: a pin
    can sit hundreds of metres from the cluster it names."""

    circle_id: str
    place_id: str
    name: str
    lat: float
    lng: float
    radius_m: float | None


@dataclass(frozen=True)
class DerivedPlace:
    """Stored place identity survives changes to its home, work or unlabeled
    classification."""

    id: int
    subject_id: str
    circle_id: str
    lat: float
    lng: float
    radius_m: float
    kind: Literal["home", "work", "unlabeled"]
    confidence: float
    label: str | None
    saved_place_id: str | None
    first_seen_ts: int = 0
    last_seen_ts: int = 0


@dataclass(frozen=True)
class PlannedPlace:
    """Reconciliation result. Preserve the existing ID when matched, otherwise
    insert a new place."""

    existing_id: int | None
    lat: float
    lng: float
    radius_m: float
    label: LabelResult
    saved_place_id: str | None
    tag_name: str | None
    stays: tuple[Stay, ...]


def _stay_dwell(stay: Stay) -> int:
    return max(0, stay.ended_ts - stay.started_ts)


def dwell_weighted_centroid(stays: Iterable[Stay]) -> tuple[float, float]:
    """Weight stay centres by dwell, falling back to equal weights when all
    durations are zero."""
    members = list(stays)
    weights = [_stay_dwell(s) for s in members]
    if not any(weights):
        weights = [1] * len(members)
    total = sum(weights)
    lat = sum(s.lat * w for s, w in zip(members, weights, strict=True)) / total
    lng = sum(s.lng * w for s, w in zip(members, weights, strict=True)) / total
    return lat, lng


def _merge_tags(tagged: Iterable[TaggedPlace]) -> list[list[TaggedPlace]]:
    """Merge nearby tags across circles by single linkage with a deterministic representative."""
    ordered = sorted(tagged, key=lambda t: (t.circle_id, t.place_id))
    groups: list[list[TaggedPlace]] = []
    for tag in ordered:
        joined = [
            g for g in groups
            if any(
                haversine_distance_m(tag.lat, tag.lng, m.lat, m.lng)
                <= TAG_MERGE_RADIUS_M
                for m in g
            )
        ]
        merged = [tag]
        for g in joined:
            merged.extend(g)
            groups.remove(g)
        groups.append(sorted(merged, key=lambda t: (t.circle_id, t.place_id)))
    groups.sort(key=lambda g: (g[0].circle_id, g[0].place_id))
    return groups


def _nearest_tag_group(
    lat: float, lng: float, groups: list[list[TaggedPlace]], *,
    match_radius_m: float, use_tag_radius: bool,
) -> int | None:
    best: tuple[float, int] | None = None
    for gi, group in enumerate(groups):
        for tag in group:
            d = haversine_distance_m(lat, lng, tag.lat, tag.lng)
            limit = match_radius_m
            if use_tag_radius and tag.radius_m is not None:
                limit = max(limit, tag.radius_m)
            if d <= limit and (best is None or (d, gi) < best):
                best = (d, gi)
    return None if best is None else best[1]


def plan_places(
    stays: list[Stay], *, existing: list[DerivedPlace],
    tagged: list[TaggedPlace], now_ms: int, tz_name: str,
    cluster_eps_m: float, cluster_min_samples: int, match_radius_m: float,
    min_nights: int, min_weekdays: int, label_freshness_days: int,
) -> list[PlannedPlace]:
    """Match saved places first, then cluster unmatched stays and attach nearby
    clusters to tags. Preserve identity by saved ID, linked dwell, then distance
    because stored coordinates can drift."""
    tag_groups = _merge_tags(tagged)
    by_tag: dict[int, list[Stay]] = {}
    untagged: list[Stay] = []
    for stay in stays:
        gi = _nearest_tag_group(
            stay.lat, stay.lng, tag_groups,
            match_radius_m=match_radius_m, use_tag_radius=True,
        )
        if gi is None:
            untagged.append(stay)
        else:
            by_tag.setdefault(gi, []).append(stay)

    derived_clusters: list[list[Stay]] = []
    for cluster in cluster_places(
        untagged, eps_m=cluster_eps_m, min_samples=cluster_min_samples,
    ):
        c_lat, c_lng = dwell_weighted_centroid(cluster)
        gi = _nearest_tag_group(
            c_lat, c_lng, tag_groups,
            match_radius_m=match_radius_m, use_tag_radius=False,
        )
        if gi is None:
            derived_clusters.append(cluster)
        else:
            by_tag.setdefault(gi, []).extend(cluster)

    drafts: list[tuple[list[Stay], TaggedPlace | None]] = [
        (sorted(members, key=lambda s: s.started_ts), tag_groups[gi][0])
        for gi, members in sorted(by_tag.items())
    ]
    drafts.extend(
        (sorted(c, key=lambda s: s.started_ts), None) for c in derived_clusters
    )

    # Identity: greedy over (saved-id match, linked dwell, -distance).
    existing_by_id = {p.id: p for p in existing}
    candidates: list[tuple[tuple[int, int, float], int, int]] = []
    centroids = [dwell_weighted_centroid(members) for members, _ in drafts]
    for di, (members, tag) in enumerate(drafts):
        overlap: dict[int, int] = {}
        for s in members:
            if s.place_id is not None and s.place_id in existing_by_id:
                overlap[s.place_id] = overlap.get(s.place_id, 0) + max(1, _stay_dwell(s))
        for place in existing:
            saved = int(tag is not None and place.saved_place_id == tag.place_id)
            linked = overlap.get(place.id, 0)
            dist = haversine_distance_m(
                centroids[di][0], centroids[di][1], place.lat, place.lng,
            )
            if saved or linked or dist <= match_radius_m:
                candidates.append(((saved, linked, -dist), di, place.id))
    candidates.sort(key=lambda c: (c[0], -c[1], -c[2]), reverse=True)
    assigned_draft: dict[int, int] = {}
    used: set[int] = set()
    for _score, di, pid in candidates:
        if di in assigned_draft or pid in used:
            continue
        assigned_draft[di] = pid
        used.add(pid)

    planned: list[PlannedPlace] = []
    for di, (members, tag) in enumerate(drafts):
        lat, lng = centroids[di]
        radius = max(
            [cluster_eps_m]
            + [haversine_distance_m(lat, lng, s.lat, s.lng) for s in members]
        )
        planned.append(PlannedPlace(
            existing_id=assigned_draft.get(di),
            lat=lat, lng=lng, radius_m=radius,
            label=label_place(
                members, now_ms=now_ms, tz_name=tz_name, min_nights=min_nights,
                min_weekdays=min_weekdays,
                label_freshness_days=label_freshness_days,
            ),
            saved_place_id=None if tag is None else tag.place_id,
            tag_name=None if tag is None else tag.name,
            stays=tuple(members),
        ))
    return planned
