"""Fold fixes and successful polls one event at a time in canonical order after the saved position
through the inclusive watermark. Decide tails on Record time so incremental and rebuilt rows
agree across silences. Recheck labels on that clock. Saved places and geocodes are snapshot
inputs. Overlap preserves IDs only within builds. Cite kind, subject and interval across builds."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from nora.domain.mobility import (
    CHUNK_GAP_MS,
    DWELL_CAP_MS,
    DerivedPlace,
    PlannedPlace,
    RawFix,
    Stay,
    TaggedPlace,
    Trip,
    circular_mean_minute,
    cluster_trips,
    collapse_duplicate_fixes,
    edit_distance,
    extract_trips,
    hour_of_week_bins,
    label_place,
    mode_address,
    plan_places,
    segment_stays,
    trailing_fix_is_settled,
)
from nora.domain.mobility_forecast import detect_stay_anomalies
from nora.domain.ports import GeocodeCacheStore
from nora.domain.rollup import (
    Event,
    EventPosition,
    FixEvent,
    FoldState,
    PollEvent,
    StoredCorridor,
    tags_sha256,
)

log = logging.getLogger("nora.analytics.rollup")


class MobilityStore(Protocol):
    """Bind writes to one build. Unbound readers follow the current build."""

    async def fold_state(self, *, subject_id: str) -> FoldState | None: ...
    async def events_since(
        self, *, person_ids: Sequence[str], circle_ids: Sequence[str],
        after: EventPosition, through_ms: int, limit: int,
    ) -> list[Event]: ...
    async def fixes_by_id(self, *, ids: Sequence[int]) -> list[RawFix]: ...
    async def commit_fold(
        self, *, subject_id: str, stays: list[Stay], trips: list[Trip],
        state: FoldState,
    ) -> None: ...
    async def mark_derived(self, *, subject_id: str, tags_sha256: str) -> None: ...
    async def stays_for_subject(self, *, subject_id: str) -> list[Stay]: ...
    async def trips_for_subject(self, *, subject_id: str) -> list[Trip]: ...
    async def places_for_subject(self, *, subject_id: str) -> list[DerivedPlace]: ...
    async def save_place(
        self, *, subject_id: str, circle_id: str, place_id: int | None,
        lat: float, lng: float, radius_m: float,
        kind: str, confidence: float, label: str | None,
        saved_place_id: str | None, first_seen_ts: int, last_seen_ts: int,
    ) -> int: ...
    async def delete_places(self, *, subject_id: str, place_ids: list[int]) -> None: ...
    async def relink_stays(
        self, *, subject_id: str, links: dict[int, int | None],
    ) -> None: ...
    async def tagged_places(self) -> list[TaggedPlace]: ...
    async def replace_occupancy(
        self, *, subject_id: str, place_id: int, bins: dict[int, int], now_ms: int
    ) -> None: ...
    async def upsert_rhythm(
        self, *, subject_id: str, place_id: int, mean_arrival_minute: float,
        mean_departure_minute: float, duration_median_ms: int,
        duration_mad_ms: int, sample_count: int, now_ms: int,
    ) -> None: ...
    async def corridors_for_subject(self, *, subject_id: str) -> list[StoredCorridor]: ...
    async def save_corridor(
        self, *, subject_id: str, corridor_id: int | None,
        sequence: tuple[str, ...], sample_count: int, first_seen_ts: int,
        last_seen_ts: int,
    ) -> int: ...
    async def delete_corridors(self, *, subject_id: str, corridor_ids: list[int]) -> None: ...
    async def relink_trips(
        self, *, subject_id: str, links: dict[int, int | None],
    ) -> None: ...


@dataclass(frozen=True)
class RollupConfig:
    tick_seconds: float
    safety_lag: int
    settled_seconds: float
    max_age_seconds: float
    #: How many Record events one read returns; the fold pages through a
    #: backlog of any size, one event at a time, so this bounds memory, never
    #: what is computed.
    batch_limit: int
    #: Kept so a config naming them still loads; the fold reads no batch to
    #: widen and has no backlog threshold (an undecided group simply stays in
    #: the window).
    backfill_batch_limit: int
    backfill_threshold: int
    grace_seconds: float
    stay_radius_m: float
    stay_min_dwell_seconds: float
    cluster_eps_m: float
    cluster_min_samples: int
    min_nights: int
    min_weekdays: int
    label_freshness_days: int
    tz_name: str = "Asia/Hong_Kong"
    anomaly_min_samples: int = 5
    anomaly_z_threshold: float = 3.0
    corridor_max_edit_distance: int = 2
    corridor_min_samples: int = 3
    corridor_cluster_batch_limit: int = 500
    min_trip_fixes: int = 2
    max_trip_duration_seconds: float = 10800.0
    # Keep separate from cluster_eps_m. The gap to the nearest non-match makes 100-500 m safe, but
    # 50 m can miss a tagged stay or cluster.
    place_match_radius_m: float = 150.0
    # Non-driving fixes can wander hundreds of metres during a long stop. Count their time without
    # moving the centre. None disables this allowance.
    stay_wander_radius_m: float | None = 400.0


@dataclass(frozen=True)
class FoldRun:
    """What one `run_once` did, for the unit rollups and the stimuli above it:
    how many events it consumed, the stays it closed, the stay in progress
    before and after, and the logical clock it reached."""

    subject_id: str
    events: int
    new_stays: tuple[Stay, ...]
    open_before: Stay | None
    open_after: Stay | None
    logical_now_ms: int
    anomalous: tuple[Stay, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.new_stays) or self.open_before != self.open_after


class MobilityRollup:
    def __init__(
        self, *, store: MobilityStore, config: RollupConfig, metrics: Any = None,
        geocode_cache: GeocodeCacheStore | None = None,
    ) -> None:
        self._store = store
        self._cfg = config
        self._metrics = metrics
        # Use only cached labels to avoid proactive Google calls. Like saved places, the cache is
        # read as a snapshot at the rebuild watermark for historical runs.
        self._geocode_cache = geocode_cache

    async def _label_for(self, *, lat: float, lng: float) -> str | None:
        if self._geocode_cache is None:
            return None
        try:
            return await self._geocode_cache.nearest_within(
                lat=lat, lng=lng, radius_m=self._cfg.cluster_eps_m,
            )
        except Exception:
            # The port promises never to raise; belt and braces so a store
            # outage costs a missing label, never a dropped cycle.
            log.exception("geocode_cache label lookup failed — leaving unlabelled")
            return None

    async def run_once(
        self, *, subject_id: str, person_ids: list[str], circle_id: str,
        through_ms: int, circle_ids: Sequence[str] | None = None,
    ) -> FoldRun:
        """Fold every Record event for this person up to `through_ms`, then
        derive what changed. Idempotent: a second call at the same watermark
        reads no event and writes nothing."""
        circles = tuple(circle_ids) if circle_ids else (circle_id,)
        state = await self._store.fold_state(subject_id=subject_id) or FoldState()
        window = await self._store.fixes_by_id(ids=list(state.window_ids))
        open_before = state.open_stay
        new_stays: list[Stay] = []
        new_trips: list[Trip] = []
        consumed = 0
        page = max(1, self._cfg.batch_limit)
        while True:
            events = await self._store.events_since(
                person_ids=person_ids, circle_ids=circles, after=state.position,
                through_ms=through_ms, limit=page,
            )
            for event in events:
                state, window, stays, trips = self._step(
                    state, window, event, subject_id=subject_id,
                    person_ids=person_ids, circle_id=circle_id,
                )
                new_stays.extend(stays)
                new_trips.extend(trips)
            consumed += len(events)
            if len(events) < page:
                break
        if consumed:
            state = dataclasses.replace(
                state, window_ids=tuple(f.id for f in window),
                tags_sha256=None if (new_stays or new_trips) else state.tags_sha256,
            )
            await self._store.commit_fold(
                subject_id=subject_id, stays=new_stays, trips=new_trips, state=state,
            )
            if self._metrics is not None:
                self._metrics.inc(
                    "nora_analytics_stays_total", value=len(new_stays), subject=subject_id,
                )
                if new_trips:
                    self._metrics.inc(
                        "nora_analytics_trips_total", value=len(new_trips),
                        subject=subject_id,
                    )
        anomalous = await self._derive(
            subject_id=subject_id, circle_id=circle_id, state=state,
            new_stays=new_stays, advanced=bool(consumed),
        )
        return FoldRun(
            subject_id=subject_id, events=consumed, new_stays=tuple(new_stays),
            open_before=open_before, open_after=state.open_stay,
            logical_now_ms=state.logical_now_ms, anomalous=tuple(anomalous),
        )

    def _step(
        self, state: FoldState, window: list[RawFix], event: Event, *,
        subject_id: str, person_ids: list[str], circle_id: str,
    ) -> tuple[FoldState, list[RawFix], list[Stay], list[Trip]]:
        """Fold one event deterministically. Late fixes cannot reopen finalized stays."""
        if isinstance(event, FixEvent):
            fix = event.fix
            now = max(state.logical_now_ms, fix.ts)
            if fix.ts <= state.frontier_ts:
                return (
                    dataclasses.replace(
                        state, position=event.position, logical_now_ms=now,
                        late_fixes=state.late_fixes + 1,
                    ),
                    window, [], [],
                )
            window = [*window, fix]
        elif isinstance(event, PollEvent):
            now = max(state.logical_now_ms, event.at_ms)
            # Polls advance time but change decisions only across deadlines. Skip other evaluations
            # to keep long rebuilds affordable.
            if not window or not self._deadline_crossed(
                window, before=state.logical_now_ms, after=now,
            ):
                return (
                    dataclasses.replace(state, position=event.position, logical_now_ms=now),
                    window, [], [],
                )
        else:
            raise TypeError(f"not a Record event: {event!r}")
        ordered = sorted(window, key=lambda f: (f.ts, f.id))
        stays, trips, trip_hold_id, stay_hold_id, open_stay = self._segment_batch(
            ordered, subject_id=subject_id, person_ids=person_ids,
            circle_id=circle_id, now_ms=now,
        )
        # Hold from the earliest undecided fix in time order. Late uploads get higher IDs, so
        # trimming by ID could repeatedly write a closed stay.
        position = {f.id: i for i, f in enumerate(ordered)}
        holds = [position[h] for h in (trip_hold_id, stay_hold_id) if h is not None]
        kept = ordered[min(holds):] if holds else []
        frontier = max(
            [state.frontier_ts, *(s.ended_ts for s in stays), *(t.ended_ts for t in trips)]
        )
        return (
            dataclasses.replace(
                state, position=event.position, logical_now_ms=now,
                frontier_ts=frontier, open_stay=open_stay,
            ),
            kept, stays, trips,
        )

    def _deadline_crossed(self, window: list[RawFix], *, before: int, after: int) -> bool:
        """Check trip and dwell deadlines. Polls cannot change duration between fixes."""
        spans = (int(self._cfg.settled_seconds * 1000), DWELL_CAP_MS)
        return any(
            before < f.ts + span <= after for f in window for span in spans
        )


    def _segment_batch(
        self, fixes: list[Any], *, subject_id: str, person_ids: list[str],
        circle_id: str, now_ms: int,
    ) -> tuple[list[Stay], list[Trip], int | None, int | None, Stay | None]:
        """Evaluate holds and stays on the latest fix or successful poll time, in ms."""
        new_stays: list[Stay] = []
        new_trips: list[Trip] = []
        raw = collapse_duplicate_fixes([
            RawFix(
                id=f.id, ts=f.ts, lat=f.lat, lng=f.lng, address=f.address,
                is_driving=f.is_driving,
            )
            for f in fixes
        ])
        min_dwell_ms = int(self._cfg.stay_min_dwell_seconds * 1000)
        # Re-read the whole undecided trip next time so it cannot be consumed in fragments.
        trip_hold_id: int | None = None
        # A spatial radius alone merges nightly visits across gaps. Counting time away as dwell
        # dilutes time-weighted home and work labels.
        chunks = _chunk_by_gap(raw, CHUNK_GAP_MS)
        last_open_stay: Stay | None = None
        for i, chunk in enumerate(chunks):
            seg = segment_stays(
                chunk, subject_id=subject_id,
                person_id=person_ids[-1],  # most-recently-supplied id, for provenance
                circle_id=circle_id,
                radius_m=self._cfg.stay_radius_m,
                min_dwell_ms=min_dwell_ms,
                wander_radius_m=self._cfg.stay_wander_radius_m,
            )
            new_stays.extend(seg.closed)
            # Trips are the complement of stays over the SAME chunks the stay
            # segmentation just walked; re-chunking here could only give a
            # different answer, never a better one.
            chunk_closed = list(seg.closed)
            open_started: int | None = None
            is_final_chunk = i == len(chunks) - 1
            # Use the same final fix and predicate as extract_trips or fixes can count as both trips
            # and stays. True resists clock settlement, False means arrival, and None uses
            # settled_seconds.
            tail_settled = trailing_fix_is_settled(
                chunk[-1], now_ms=now_ms,
                settled_seconds=self._cfg.settled_seconds,
            )
            # Frequent resting fixes can keep the clock from settling, and a noisy driving flag can
            # prevent closure. The same minimum dwell as stay closure overrides both, accepting one
            # stay in prolonged gridlock.
            tail_dwelled = (
                seg.open_stay is not None
                and seg.open_stay.ended_ts - seg.open_stay.started_ts
                >= min_dwell_ms
            )
            # An unsettled moving tail has no cutoff or closable stay. Leave both unset so held trip
            # fixes cannot also become a stay.
            tail_is_movement = (
                is_final_chunk and not tail_settled and not tail_dwelled
            )
            if seg.open_stay is not None and not tail_is_movement:
                if is_final_chunk:
                    # Even a moving fix can form a trailing group. Cutting every tick would split a
                    # drive. Only a settled or dwelled final tail needs a trip cutoff while
                    # departure is unknown.
                    last_open_stay = seg.open_stay
                    open_started = seg.open_stay.started_ts
                elif seg.open_stay.ended_ts - seg.open_stay.started_ts >= min_dwell_ms:
                    # The next chunk proves a gap, so close the tail under the same dwell rule as
                    # segment_stays.
                    new_stays.append(seg.open_stay)
                    # Include this closure in trip extraction or stationary fixes become a
                    # zero-speed trip. Short stops stay excluded.
                    chunk_closed.append(seg.open_stay)
            # Only the final tail needs settlement. An observed gap decides earlier chunks, so
            # now_ms=None flushes them unconditionally.
            chunk_trips, held_back = extract_trips(
                chunk, chunk_closed, subject_id=subject_id,
                person_id=person_ids[-1], circle_id=circle_id,
                min_trip_fixes=self._cfg.min_trip_fixes,
                open_stay_started_ts=open_started,
                now_ms=now_ms if is_final_chunk else None,
                settled_seconds=(
                    self._cfg.settled_seconds if is_final_chunk else None
                ),
                max_trip_duration_seconds=(
                    self._cfg.max_trip_duration_seconds
                    if is_final_chunk else None
                ),
            )
            # Hold movement into a provisional stop until dwell or timeout. Jitter can dissolve the
            # stop and leave a phantom second trip. Even a short approach may prove to be a sparse
            # drive.
            provisional_stop = (
                open_started is not None
                and seg.open_stay is not None
                and seg.open_stay.ended_ts - seg.open_stay.started_ts < min_dwell_ms
                and (now_ms - chunk[-1].ts) / 1000 < DWELL_CAP_MS / 1000
            )
            if (
                provisional_stop and chunk_trips
                and not any(c.started_ts > chunk_trips[-1].ended_ts for c in chunk_closed)
            ):
                provisional = chunk_trips.pop()
                held_back = held_back or [
                    f for f in chunk if f.ts >= provisional.started_ts
                ]
            elif provisional_stop and not held_back and open_started is not None:
                settled_end = max((c.ended_ts for c in chunk_closed), default=None)
                last_trip_end = chunk_trips[-1].ended_ts if chunk_trips else None
                floor = max(
                    (x for x in (settled_end, last_trip_end) if x is not None),
                    default=None,
                )
                held_back = [
                    f for f in chunk
                    if f.ts < open_started and (floor is None or f.ts > floor)
                ]
            new_trips.extend(chunk_trips)
            if held_back:
                # The EARLIEST held fix (held_back is in time order): the
                # fold keeps its window from there, by position in time.
                trip_hold_id = held_back[0].id
        # Keep the full group until a radius break or a fix or poll proves enough time has passed.
        # Advancing early loses the arrival and can drop the stay.
        stay_hold_id: int | None = None
        if last_open_stay is not None:
            elapsed_s = (now_ms - last_open_stay.ended_ts) / 1000
            span_ms = last_open_stay.ended_ts - last_open_stay.started_ts
            if (
                elapsed_s >= DWELL_CAP_MS / 1000
                and span_ms >= min_dwell_ms
            ):
                # Close and hold share DWELL_CAP_MS (~31.7 min). Ordinary gaps reach 30 min, so the
                # 15 min trip clock would fragment stays and distort duration anomalies.
                new_stays.append(last_open_stay)
            if elapsed_s >= DWELL_CAP_MS / 1000:
                # Release even short drive-bys at the cap so they cannot stall the fold. Keep a
                # radius-breaking fix after the group or the next arrival starts one fix late.
                undecided = [f.id for f in fixes if f.ts > last_open_stay.ended_ts]
                if undecided:
                    stay_hold_id = undecided[0]
            elif elapsed_s < DWELL_CAP_MS / 1000:
                # Hold even a single fix until the same cap. Life360 rests at one fix per 10-55 min,
                # so sparse fixes must accumulate across ticks to reach minimum dwell.
                stay_hold_id = next(
                    (
                        f.id for f in fixes
                        if f.ts >= last_open_stay.started_ts
                    ),
                    fixes[0].id,
                )
        open_stay: Stay | None = None
        if (
            last_open_stay is not None
            and (now_ms - last_open_stay.ended_ts) / 1000 < DWELL_CAP_MS / 1000
            and last_open_stay.ended_ts - last_open_stay.started_ts >= min_dwell_ms
        ):
            # Expose only a trailing stay that reached minimum dwell and has yet to close on Record
            # time.
            open_stay = last_open_stay
        return new_stays, new_trips, trip_hold_id, stay_hold_id, open_stay

    async def _derive(
        self, *, subject_id: str, circle_id: str, state: FoldState,
        new_stays: list[Stay], advanced: bool,
    ) -> list[Stay]:
        """Replan on changed stays, trips or tags, else relabel; return new anomalous stays."""
        if not advanced and state.tags_sha256 is not None:
            return []
        now = state.logical_now_ms
        # The fold is committed. A cleared tags_sha256 forces a retry if planning fails.
        try:
            tags = await self._store.tagged_places()
            digest = tags_sha256(tags)
            all_stays = await self._store.stays_for_subject(subject_id=subject_id)
            if state.tags_sha256 == digest:
                await self._recheck_labels(
                    subject_id=subject_id, all_stays=all_stays, now_ms=now,
                )
                return []
            anomalous = await self._reconcile_places(
                subject_id=subject_id, circle_id=circle_id, all_stays=all_stays,
                new_stays=new_stays, tags=tags, now_ms=now,
            )
            await self._derive_corridors(subject_id=subject_id)
            await self._store.mark_derived(subject_id=subject_id, tags_sha256=digest)
            return anomalous
        except Exception:
            log.exception(
                "place/corridor derivation failed for %s — the fold is committed; "
                "the next run derives again", subject_id,
            )
            return []

    async def _place_label(
        self, *, lat: float, lng: float, tag_name: str | None,
        stays: Sequence[Stay], now_ms: int,
    ) -> str | None:
        """Prefer household tags, cached Google labels, then the modal Life360 stay address."""
        if tag_name is not None:
            return tag_name
        label = await self._label_for(lat=lat, lng=lng)
        if label is not None:
            return label
        return mode_address(s.address for s in stays)

    async def _recheck_labels(
        self, *, subject_id: str, all_stays: list[Stay], now_ms: int,
    ) -> None:
        """Refresh from linked stays at Record time without moving places or renaming saved tags."""
        for place in await self._store.places_for_subject(subject_id=subject_id):
            linked = sorted(
                (s for s in all_stays if s.place_id == place.id),
                key=lambda s: s.started_ts,
            )
            if not linked:
                continue
            recheck = label_place(
                linked, now_ms=now_ms, tz_name=self._cfg.tz_name,
                min_nights=self._cfg.min_nights,
                min_weekdays=self._cfg.min_weekdays,
                label_freshness_days=self._cfg.label_freshness_days,
            )
            name = place.label if place.saved_place_id is not None else await self._place_label(
                lat=place.lat, lng=place.lng, tag_name=None, stays=linked, now_ms=now_ms,
            )
            if (recheck.kind, recheck.confidence, name) == (
                place.kind, place.confidence, place.label,
            ):
                continue
            await self._store.save_place(
                subject_id=subject_id, circle_id=place.circle_id,
                place_id=place.id, lat=place.lat, lng=place.lng,
                radius_m=place.radius_m, kind=recheck.kind,
                confidence=recheck.confidence, label=name,
                saved_place_id=place.saved_place_id,
                first_seen_ts=place.first_seen_ts, last_seen_ts=place.last_seen_ts,
            )
            if (
                self._metrics is not None
                and recheck.kind == "unlabeled" and place.kind != "unlabeled"
            ):
                self._metrics.inc("nora_analytics_unlabeled_total", subject=subject_id)

    async def _reconcile_places(
        self, *, subject_id: str, circle_id: str, all_stays: list[Stay],
        new_stays: list[Stay], tags: list[TaggedPlace], now_ms: int,
    ) -> list[Stay]:
        """Diff the whole plan. Only IDs depend on stored overlap, so rebuilds can change them."""
        existing = await self._store.places_for_subject(subject_id=subject_id)
        existing_by_id = {p.id: p for p in existing}
        plan = plan_places(
            all_stays, existing=existing, tagged=tags, now_ms=now_ms,
            tz_name=self._cfg.tz_name, cluster_eps_m=self._cfg.cluster_eps_m,
            cluster_min_samples=self._cfg.cluster_min_samples,
            match_radius_m=self._cfg.place_match_radius_m,
            min_nights=self._cfg.min_nights, min_weekdays=self._cfg.min_weekdays,
            label_freshness_days=self._cfg.label_freshness_days,
        )
        links: dict[int, int | None] = {}
        kept: set[int] = set()
        for planned in plan:
            prior = (
                existing_by_id.get(planned.existing_id)
                if planned.existing_id is not None else None
            )
            label = await self._planned_label(planned, now_ms=now_ms)
            first_seen = min(s.started_ts for s in planned.stays)
            last_seen = max(s.ended_ts for s in planned.stays)
            unchanged = prior is not None and (
                prior.lat, prior.lng, prior.radius_m, prior.kind,
                prior.confidence, prior.label, prior.saved_place_id,
                prior.first_seen_ts, prior.last_seen_ts,
            ) == (
                planned.lat, planned.lng, planned.radius_m, planned.label.kind,
                planned.label.confidence, label, planned.saved_place_id,
                first_seen, last_seen,
            )
            if unchanged and planned.existing_id is not None:
                place_id = planned.existing_id
            else:
                place_id = await self._store.save_place(
                    subject_id=subject_id, circle_id=circle_id,
                    place_id=planned.existing_id,
                    lat=planned.lat, lng=planned.lng, radius_m=planned.radius_m,
                    kind=planned.label.kind, confidence=planned.label.confidence,
                    label=label, saved_place_id=planned.saved_place_id,
                    first_seen_ts=first_seen, last_seen_ts=last_seen,
                )
                if self._metrics is not None:
                    self._metrics.inc(
                        "nora_analytics_places_total",
                        subject=subject_id, kind=planned.label.kind,
                    )
            kept.add(place_id)
            for s in planned.stays:
                links[s.started_ts] = place_id

        changed_links: dict[int, int | None] = {}
        for s in all_stays:
            # Overwrite stale links before dropping places so links never outlive their target.
            target = links.get(s.started_ts)
            if target != s.place_id:
                changed_links[s.started_ts] = target
        await self._store.relink_stays(subject_id=subject_id, links=changed_links)
        await self._store.delete_places(
            subject_id=subject_id,
            place_ids=sorted(pid for pid in existing_by_id if pid not in kept),
        )
        members: dict[int, list[Stay]] = {}
        for s in all_stays:
            target = links.get(s.started_ts)
            if target is not None:
                members.setdefault(target, []).append(s)
        # Check every kept place. A failed occupancy write can leave its links current on retry, and
        # diffing avoids an unnecessary version.
        for place_id in sorted(kept):
            await self._rebuild_rhythm(
                subject_id=subject_id, place_id=place_id,
                stays=members.get(place_id, []),
            )
        anomalous: list[Stay] = []
        if new_stays:
            # Anomalies are computed on read, never stored, because a relink would stale them. Score
            # new stays against the new links for the deviation stimulus.
            linked = [
                dataclasses.replace(s, place_id=links.get(s.started_ts))
                for s in all_stays
            ]
            by_start = {s.started_ts: s for s in linked}
            for new in new_stays:
                stay = by_start.get(new.started_ts)
                if stay is None:
                    continue
                found = detect_stay_anomalies(
                    stay, history=linked, tz_name=self._cfg.tz_name,
                    min_samples=self._cfg.anomaly_min_samples,
                    z_threshold=self._cfg.anomaly_z_threshold,
                    novelty_radius_m=self._cfg.cluster_eps_m,
                )
                if found:
                    anomalous.append(stay)
                if self._metrics is not None:
                    for anomaly in found:
                        self._metrics.inc(
                            "nora_analytics_anomalies_total",
                            subject=subject_id, kind=anomaly.kind,
                        )
        return anomalous

    async def _planned_label(self, planned: PlannedPlace, *, now_ms: int) -> str | None:
        return await self._place_label(
            lat=planned.lat, lng=planned.lng, tag_name=planned.tag_name,
            stays=planned.stays, now_ms=now_ms,
        )

    async def _rebuild_rhythm(
        self, *, subject_id: str, place_id: int, stays: list[Stay],
    ) -> None:
        """Recompute dwell per local hour-of-week and rhythm so relinked stays leave no residue."""
        # Timestamp the row at the newest stay end, independent of wall time.
        as_of = max((s.ended_ts for s in stays), default=0)
        bins: dict[int, int] = {}
        for s in stays:
            for how, dwell in hour_of_week_bins(
                s.started_ts, s.ended_ts, self._cfg.tz_name,
            ).items():
                bins[how] = bins.get(how, 0) + dwell
        await self._store.replace_occupancy(
            subject_id=subject_id, place_id=place_id, bins=bins, now_ms=as_of,
        )
        if self._metrics is not None:
            self._metrics.inc(
                "nora_analytics_occupancy_bins_total",
                value=len(bins), subject=subject_id,
            )
        if not stays:
            return
        tz = ZoneInfo(self._cfg.tz_name)
        durations = sorted(float(s.ended_ts - s.started_ts) for s in stays)
        median_ms = _median(durations)
        mad_ms = _median(sorted(abs(d - median_ms) for d in durations))
        await self._store.upsert_rhythm(
            subject_id=subject_id, place_id=place_id,
            mean_arrival_minute=circular_mean_minute(
                [_local_minute_of_day(s.started_ts, tz) for s in stays]
            ),
            mean_departure_minute=circular_mean_minute(
                [_local_minute_of_day(s.ended_ts, tz) for s in stays]
            ),
            duration_median_ms=int(median_ms), duration_mad_ms=int(mad_ms),
            sample_count=len(stays), now_ms=as_of,
        )

    async def _derive_corridors(self, *, subject_id: str) -> None:
        """Recompute from all trips so arrival order cannot determine membership."""
        trips = await self._store.trips_for_subject(subject_id=subject_id)
        # Empty road sequences would match every short corridor by edit distance.
        named = sorted(
            (t for t in trips if t.corridor), key=lambda t: t.started_ts, reverse=True,
        )
        # Bound quadratic clustering to the newest named trips. Only those trips can establish
        # corridors before the remaining trips are assigned.
        pool = named[: self._cfg.corridor_cluster_batch_limit]
        clusters = [
            list(c) for c in cluster_trips(
                pool, max_edit_distance=self._cfg.corridor_max_edit_distance,
                min_samples=self._cfg.corridor_min_samples,
            )
        ]
        reps = [_representative(c) for c in clusters]
        clustered = {t.started_ts for c in clusters for t in c}
        # Assign older trips and noise to the nearest representative within the same distance bound.
        for trip in named:
            if trip.started_ts in clustered:
                continue
            best: tuple[int, int] | None = None
            for i, rep in enumerate(reps):
                d = edit_distance(trip.corridor, rep)
                if d <= self._cfg.corridor_max_edit_distance and (
                    best is None or (d, i) < best
                ):
                    best = (d, i)
            if best is not None:
                clusters[best[1]].append(trip)

        existing = await self._store.corridors_for_subject(subject_id=subject_id)
        existing_ids = {c.id for c in existing}
        stored_link = {t.started_ts: t.corridor_id for t in trips}
        # Keep IDs greedily by greatest overlap.
        candidates: list[tuple[int, int, int]] = []
        for ci, members in enumerate(clusters):
            overlap: dict[int, int] = {}
            for t in members:
                cid = stored_link.get(t.started_ts)
                if cid is not None and cid in existing_ids:
                    overlap[cid] = overlap.get(cid, 0) + 1
            candidates.extend((n, ci, cid) for cid, n in overlap.items())
        candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
        keeps: dict[int, int] = {}
        used: set[int] = set()
        for _n, ci, cid in candidates:
            if ci in keeps or cid in used:
                continue
            keeps[ci] = cid
            used.add(cid)

        by_id = {c.id: c for c in existing}
        links: dict[int, int | None] = {}
        kept: set[int] = set()
        for ci, members in enumerate(clusters):
            starts = [t.started_ts for t in members]
            wanted = (reps[ci], len(members), min(starts), max(starts))
            keep = keeps.get(ci)
            prior = by_id.get(keep) if keep is not None else None
            if prior is not None and (
                prior.sequence, prior.sample_count, prior.first_seen_ts, prior.last_seen_ts,
            ) == wanted:
                cid = prior.id
            else:
                cid = await self._store.save_corridor(
                    subject_id=subject_id, corridor_id=keep, sequence=reps[ci],
                    sample_count=len(members), first_seen_ts=min(starts),
                    last_seen_ts=max(starts),
                )
                if self._metrics is not None:
                    self._metrics.inc(
                        "nora_analytics_corridors_total", subject=subject_id,
                        outcome="created" if prior is None else "reconfirmed",
                    )
            kept.add(cid)
            for t in members:
                links[t.started_ts] = cid
        changed = {
            t.started_ts: links.get(t.started_ts) for t in trips
            if links.get(t.started_ts) != t.corridor_id
        }
        await self._store.relink_trips(subject_id=subject_id, links=changed)
        await self._store.delete_corridors(
            subject_id=subject_id, corridor_ids=sorted(existing_ids - kept),
        )


def _representative(members: Sequence[Trip]) -> tuple[str, ...]:
    """Use the most common sequence, breaking ties by most recent trip."""
    counts: dict[tuple[str, ...], int] = {}
    for t in sorted(members, key=lambda t: t.started_ts, reverse=True):
        counts[t.corridor] = counts.get(t.corridor, 0) + 1
    return max(counts, key=lambda seq: counts[seq])


def _median(ordered: list[float]) -> float:
    n = len(ordered)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def _local_minute_of_day(ts_ms: int, tz: ZoneInfo) -> float:
    local = datetime.fromtimestamp(ts_ms / 1000, tz=tz)
    return local.hour * 60.0 + local.minute + local.second / 60.0


def _chunk_by_gap(fixes: list[RawFix], gap_ms: int) -> list[list[RawFix]]:
    """Split time-ordered fixes at gaps exceeding gap_ms to separate repeat visits."""
    if not fixes:
        return []
    chunks: list[list[RawFix]] = [[fixes[0]]]
    for prev, cur in pairwise(fixes):
        if cur.ts - prev.ts > gap_ms:
            chunks.append([])
        chunks[-1].append(cur)
    return chunks
