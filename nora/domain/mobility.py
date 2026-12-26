"""Derive stays, trips and places from ordered fixes."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import groupby, pairwise
from statistics import fmean, median
from typing import Literal
from zoneinfo import ZoneInfo

from nora.domain.presence import haversine_distance_m

__all__ = [
    "CHUNK_GAP_MS",
    "DWELL_CAP_MS",
    "HELD_IN_STAY",
    "DerivedPlace",
    "LabelResult",
    "PlannedPlace",
    "RawFix",
    "Segmenter",
    "Stay",
    "TaggedPlace",
    "Trip",
    "best_corridor_match",
    "circular_mean_minute",
    "cluster_places",
    "cluster_trips",
    "dwell_weighted_centroid",
    "edit_distance",
    "hour_of_week",
    "hour_of_week_bins",
    "label_place",
    "mode_address",
    "plan_places",
    "robust_z_score",
    "weekday_work_ms",
]

# The longest a resting phone normally goes between positions: gaps within a stay run p90
# 1,805 s and p99 1,828 s. A longer silence is remarkable; it never ends a stay.
DWELL_CAP_MS = 1_900_000

# A stay in progress keeps this many of its newest fixes, for its address; its circle and
# times are kept in the stay itself.
HELD_IN_STAY = 200

# Past this much silence nothing is known in between, so nothing is joined across it.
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
    is_driving: bool | None = None


@dataclass(frozen=True)
class Stay:
    """A time somebody was at one spot for at least the minimum dwell. Its centre is the
    mean of the fixes within the stay radius."""

    subject_id: str
    person_id: str
    circle_id: str
    started_ts: int
    ended_ts: int
    lat: float
    lng: float
    radius_m: float
    fix_count: int
    # The most frequent address of its fixes, kept because they are pruned before it is.
    address: str | None = None
    # Link to the derived place only once its geometry is known. None is both «not yet
    # checked» and «outside every place»: a later place may still contain this stay.
    place_id: int | None = None


@dataclass(frozen=True)
class Trip:
    """The fixes between two stays, however long it took."""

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


def _trip_neighbors(i: int, trips: list[Trip], max_edit_distance: int) -> list[int]:
    # Lengths this far apart already differ too much; a long drive is costly to compare.
    return [
        j for j in range(len(trips))
        if j != i and abs(len(trips[i].corridor) - len(trips[j].corridor)) <= max_edit_distance
        and edit_distance(trips[i].corridor, trips[j].corridor) <= max_edit_distance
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


class Segmenter:
    """Cuts one person's fixes, in strictly rising time, into stays and the trips between them.
    Moving until those of the last `min_dwell_ms` lie in one circle, staying until two in a row
    lie outside. `held` and `open_stay` are its whole state, so a run can resume from them."""

    def __init__(
        self, *, subject_id: str, person_id: str, circle_id: str, radius_m: float,
        min_dwell_ms: int, min_trip_fixes: int, wander_radius_m: float | None = None,
        open_stay: Stay | None = None, held: Iterable[RawFix] = (),
    ) -> None:
        self._subject_id, self._person_id, self._circle_id = subject_id, person_id, circle_id
        self._radius_m = radius_m
        self._min_dwell_ms = min_dwell_ms
        self._min_trip_fixes = min_trip_fixes
        self._wander_radius_m = wander_radius_m
        self._stay = open_stay
        #: The newest `HELD_IN_STAY` fixes of the stay in progress, or all since the last one.
        self.held: list[RawFix] = list(held)

    @property
    def open_stay(self) -> Stay | None:
        """The stay in progress, until the last fix inside it."""
        if self._stay is None:
            return None
        end = self._stay.ended_ts
        return replace(
            self._stay, address=mode_address(f.address for f in self.held if f.ts <= end),
        )

    def add(self, fix: RawFix) -> tuple[list[Stay], list[Trip]]:
        """Take the next fix; return the stays and trips it completes."""
        stays: list[Stay] = []
        trips: list[Trip] = []
        # Held fixes can be gone by now, forgotten on request; the stay itself says when it was.
        last = max(
            self.held[-1].ts if self.held else 0,
            self._stay.ended_ts if self._stay else 0,
        ) or fix.ts
        if fix.ts - last > CHUNK_GAP_MS:
            if self._stay is not None:
                stays.append(self._leave())
            else:
                trips.extend(self._trip(self.held))
            self.held = []
        self.held.append(fix)
        if self._stay is not None:
            if self._extend(self._stay, fix):
                del self.held[:-HELD_IN_STAY]
                return stays, trips
            if len(self.held) < 2 or self.held[-2].ts <= self._stay.ended_ts:
                return stays, trips  # The first one outside may be a stray reading.
            stays.append(self._leave())
            self.held = self.held[-2:]
        trips.extend(self._arrive())
        return stays, trips

    def _leave(self) -> Stay:
        stay = self.open_stay
        if stay is None:
            raise RuntimeError("no stay to leave")
        self._stay = None
        return stay

    def _extend(self, stay: Stay, fix: RawFix) -> bool:
        away = haversine_distance_m(fix.lat, fix.lng, stay.lat, stay.lng)
        count = stay.fix_count + 1
        if away <= self._radius_m:
            self._stay = replace(
                stay, ended_ts=fix.ts, fix_count=count, radius_m=max(stay.radius_m, away),
                lat=stay.lat + (fix.lat - stay.lat) / count,
                lng=stay.lng + (fix.lng - stay.lng) / count,
            )
            return True
        # A phone at rest scatters by hundreds of metres. That lengthens a stay and never moves it.
        if (
            self._wander_radius_m is not None and away <= self._wander_radius_m
            and fix.is_driving is not True
        ):
            self._stay = replace(stay, ended_ts=fix.ts, fix_count=count)
            return True
        return False

    def _arrive(self) -> list[Trip]:
        """Begin a stay if the last fixes are one; return the trip that led to it."""
        held = self.held
        first = len(held) - 1
        while first >= 0 and held[-1].ts - held[first].ts < self._min_dwell_ms:
            first -= 1
        if first < 0:
            return []
        lat = median(f.lat for f in held[first:])
        lng = median(f.lng for f in held[first:])

        def near(f: RawFix) -> bool:
            return haversine_distance_m(f.lat, f.lng, lat, lng) <= self._radius_m

        if not all(near(f) for f in held[first:]):
            return []
        while first > 0 and near(held[first - 1]):
            first -= 1
        way, self.held = held[:first], held[first:]
        lat, lng = fmean(f.lat for f in self.held), fmean(f.lng for f in self.held)
        self._stay = Stay(
            subject_id=self._subject_id, person_id=self._person_id, circle_id=self._circle_id,
            started_ts=self.held[0].ts, ended_ts=self.held[-1].ts,
            lat=lat, lng=lng, fix_count=len(self.held),
            radius_m=max(haversine_distance_m(f.lat, f.lng, lat, lng) for f in self.held),
        )
        return self._trip(way)

    def _trip(self, way: list[RawFix]) -> list[Trip]:
        if len(way) < self._min_trip_fixes:
            return []
        distance_m = sum(
            haversine_distance_m(a.lat, a.lng, b.lat, b.lng) for a, b in pairwise(way)
        )
        roads = [address for address, _ in groupby(f.address for f in way if f.address)]
        return [Trip(
            subject_id=self._subject_id, person_id=self._person_id, circle_id=self._circle_id,
            started_ts=way[0].ts, ended_ts=way[-1].ts, distance_m=distance_m,
            avg_speed_kmh=distance_m / (way[-1].ts - way[0].ts) * 3600,
            fix_count=len(way), corridor=tuple(roads),
        )]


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

# That sum alone calls a daily lunch or gym stop work after a few weeks. Half a day within the work
# hours passes this; a shorter one stays unlabeled, which is better than a made-up workplace.
_MIN_USUAL_WORKDAY_MS = 3 * 3_600_000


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
    stays: Sequence[Stay | Trip], tz: ZoneInfo, start_hour: int, end_hour: int,
    *, weekdays_only: bool,
) -> dict[int, int]:
    """Local-window overlap of each supporting day, by its midnight."""
    days: dict[int, int] = {}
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
                    days[day_ms] = days.get(day_ms, 0) + overlap
            day_ms += _DAY_MS
            midnight += timedelta(days=1)
    return days


def weekday_work_ms(spans: Sequence[Stay | Trip], tz_name: str) -> dict[int, int]:
    """How much of each weekday's working hours lies in these spans, by the day's midnight."""
    return _windowed_dwell(spans, ZoneInfo(tz_name), _WORK_START_HOUR, _WORK_END_HOUR,
                           weekdays_only=True)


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

    night_days = _windowed_dwell(
        stays, tz, _NIGHT_START_HOUR, _NIGHT_END_HOUR, weekdays_only=False
    )
    work_days = weekday_work_ms(stays, tz_name)
    work_dwell = sum(work_days.values())
    night_share = sum(night_days.values()) / total_dwell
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
    in_work_hours = (
        work_share >= 0.5
        and night_share < 0.1
        and work_dwell >= _MIN_WORK_DWELL_MS
        and len(work_days) >= min_weekdays
    )
    if is_home and in_work_hours:
        # A cluster cannot be both — carrying substantial dwell in BOTH
        # windows is exactly the ambiguous signal
        # fail-closed labelling exists to catch. Never pick one arbitrarily.
        return LabelResult(kind="unlabeled", confidence=0.0, most_recent_support_ts=None)
    if is_home:
        support = max(night_days, default=None)
    elif in_work_hours and median(work_days.values()) >= _MIN_USUAL_WORKDAY_MS:
        support = max(work_days, default=None)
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


def _nearest_tag(
    lat: float, lng: float, tags: list[TaggedPlace], *,
    match_radius_m: float, use_tag_radius: bool,
) -> int | None:
    """Index of the nearest tag in range; `tags` is sorted by `(circle_id, place_id)`."""
    best: tuple[float, int] | None = None
    for ti, tag in enumerate(tags):
        d = haversine_distance_m(lat, lng, tag.lat, tag.lng)
        limit = match_radius_m
        if use_tag_radius and tag.radius_m is not None:
            limit = max(limit, tag.radius_m)
        if d <= limit and (best is None or (d, ti) < best):
            best = (d, ti)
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
    tags = sorted(tagged, key=lambda t: (t.circle_id, t.place_id))
    by_tag: dict[int, list[Stay]] = {}
    untagged: list[Stay] = []
    for stay in stays:
        ti = _nearest_tag(
            stay.lat, stay.lng, tags,
            match_radius_m=match_radius_m, use_tag_radius=True,
        )
        if ti is None:
            untagged.append(stay)
        else:
            by_tag.setdefault(ti, []).append(stay)

    derived_clusters: list[list[Stay]] = []
    for cluster in cluster_places(
        untagged, eps_m=cluster_eps_m, min_samples=cluster_min_samples,
    ):
        c_lat, c_lng = dwell_weighted_centroid(cluster)
        ti = _nearest_tag(
            c_lat, c_lng, tags,
            match_radius_m=match_radius_m, use_tag_radius=False,
        )
        if ti is None:
            derived_clusters.append(cluster)
        else:
            by_tag.setdefault(ti, []).extend(cluster)

    drafts: list[tuple[list[Stay], TaggedPlace | None]] = [
        (sorted(members, key=lambda s: s.started_ts), tags[ti])
        for ti, members in sorted(by_tag.items())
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
