"""Record selected provider observations under the active identity backend.

File collection uses operator mappings; managed collection resolves current
verified accounts under the managed mutation boundary before each fix write.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nora.domain.ports import SourceHealthLog
from nora.domain.presence import PresenceFix
from nora.domain.presence_circles import CircleObservation, checked_observations
from nora.infra.life360 import CircleRead, Life360Client, Member, ReadStatus
from nora.infra.sql.presence import PresenceStore
from nora.obs.tracing import annotate, failed, poll_span
from nora.people import ManagedPresenceAccounts

log = logging.getLogger("nora.presence.collector")

# The exponential back-off ceiling: a banned client is retried no more often than
# once an hour, however many failures accrue. The floor is the cadence; the
# growth is `cadence * 2^failures` (never hammer the credential POST).
MAX_BACKOFF_SECONDS = 3600.0
# Ceiling on the back-off/still EXPONENT (not the result) so `2**n` cannot
# overflow float after days of stillness or a long ban; the result is bounded by
# the still-ceiling / MAX_BACKOFF regardless.
_EXP_CAP = 32

# How often a circle's saved PLACES refresh. Places are static
# household landmarks — an hourly read is generous, and it rides the member
# cycle so it can never out-poll the back-off.
PLACES_REFRESH_SECONDS = 3600.0

# How often the retention sweep runs. Off the write path, like the record
# store's prune; a movement history bounded by 180 days does not need pruning
# more than a few times a day.
PRUNE_INTERVAL_SECONDS = 6 * 3600.0

# How long one `source_health` poll row may take to write before the cycle
# gives up on it (counted, never raised).
HEALTH_WRITE_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class CircleSpec:
    """A selected circle, with operator member mappings for the file backend."""

    circle_id: str
    members: Mapping[str, str]   # life360_member_id -> person_id

    def person_id_for(self, life360_id: str) -> str | None:
        return self.members.get(life360_id)


class PresenceCollector:
    """Collects presence for one or more circles into `PresenceStore`."""

    def __init__(
        self,
        *,
        client: Life360Client,
        store: PresenceStore,
        circles: Sequence[CircleSpec],
        cadence_seconds: float,
        cadence_moving_seconds: float | None = None,
        cadence_still_seconds: float | None = None,
        metrics: Any = None,
        health_log: SourceHealthLog | None = None,
        managed_accounts: ManagedPresenceAccounts | None = None,
        still_on: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._client = client
        # Asked before each call to the provider and before what it answered is kept, so that
        # nothing is taken once collecting is switched off. None where it stays as it started.
        self._still_on = still_on
        self._managed_accounts = managed_accounts
        self._observed_members: dict[str, tuple[int, tuple[str, ...]]] = {}
        # Append every poll outcome so absence requires proven coverage. None disables recording.
        self._health_log = health_log
        self._store = store
        self._circles = circles
        self._cadence_seconds = cadence_seconds
        # Adaptive band. Default to the fixed cadence at both ends when a
        # caller omits them, giving a constant interval.
        self._cadence_moving_seconds = (
            cadence_moving_seconds if cadence_moving_seconds is not None else cadence_seconds
        )
        self._cadence_still_seconds = (
            cadence_still_seconds if cadence_still_seconds is not None else cadence_seconds
        )
        self._metrics = metrics
        self._last_success_ms: dict[str, int] = {}
        # Until first success, age from first attempt distinguishes an always-failing collector from
        # one that never started.
        self._first_seen_ms: dict[str, int] = {}
        # Track next eligible times separately. Static places wait a full interval after success.
        # Consecutive failures back off exponentially to avoid repeated credential posts on 403.
        # Success clears retry state.
        self._places_fetched_ms: dict[str, int] = {}
        self._places_retry_ms: dict[str, int] = {}
        self._places_failures: dict[str, int] = {}
        # Zero means a driver was present, requiring fast polling. Consecutive successful still
        # reads ramp toward the ceiling.
        self._still_cycles: dict[str, int] = {}
        #: Persons each circle's last read listed, so one it drops is recorded unlocatable.
        self._seen: dict[str, set[str]] = {}
        self._seeded: set[str] = set()

    async def _is_on(self) -> bool | None:
        """None where it cannot be told: nothing is collected then either."""
        if self._still_on is None:
            return True
        try:
            return await self._still_on()
        except Exception as exc:  # noqa: BLE001 — what cannot be told keeps it shut
            log.error("whether to collect cannot be read: %s", type(exc).__name__)
            return None

    def _fresh_members(self, now_ms: int) -> dict[str, tuple[str, ...]]:
        ttl_ms = int(max(self._cadence_seconds, self._cadence_still_seconds) * 2000)
        return {cid: ids for cid, (observed, ids) in self._observed_members.items()
                if 0 <= now_ms - observed <= ttl_ms}

    def collection_ready(self, *, now_ms: int) -> bool:
        if self._managed_accounts is None:
            return True
        fresh = self._fresh_members(now_ms)
        return bool(self._circles) and all(c.circle_id in fresh for c in self._circles)

    @property
    def managed(self) -> bool:
        return self._managed_accounts is not None

    def observations(self, *, now_ms: int) -> tuple[CircleObservation, ...]:
        rows = tuple(CircleObservation(cid, observed, members)
                     for cid, (observed, members) in self._observed_members.items())
        return checked_observations(rows, expected=tuple(c.circle_id for c in self._circles),
            now_ms=now_ms,
            ttl_ms=int(max(self._cadence_seconds, self._cadence_still_seconds) * 2000))

    def circle_summary(self) -> list[dict[str, object]]:
        """File mapping counts or fresh provider observation counts; unknown stays unknown."""
        if self._managed_accounts is None:
            return [{"circle_id": c.circle_id, "members": len(c.members)} for c in self._circles]
        fresh = self._fresh_members(int(time.time() * 1000))
        return [{"circle_id": c.circle_id,
                 "observed_members": len(fresh[c.circle_id]) if c.circle_id in fresh else None}
                for c in self._circles]

    async def collect_once(self, circle: CircleSpec, *, now_ms: int) -> CircleRead:
        """Collect advancing fixes and publish liveness without raising. Flag empty or non-JSON
        responses and return the read so the loop can pace retries."""
        on = await self._is_on()
        self._first_seen_ms.setdefault(circle.circle_id, now_ms)
        if on:
            read = await self._client.read_circle(circle_id=circle.circle_id, now_ms=now_ms)
            on = await self._is_on()
        if not on:
            if on is False:  # switched off is not stalled; what cannot be told is
                self._last_success_ms[circle.circle_id] = now_ms
            self._publish_liveness(circle.circle_id, now_ms)
            return CircleRead(ReadStatus.UNAVAILABLE, detail="not switched on")
        self._count("nora_presence_reads_total", circle=circle.circle_id, status=read.status.value)

        self._observe(circle, read, now_ms=now_ms)
        if read.status is ReadStatus.CHALLENGE:
            # The client already alarmed `nora_presence_auth_alarms_total`; the
            # canary is the collector's own view of the same breakage.
            self._count("nora_presence_canary_total", reason="non_json")
        if read.status is not ReadStatus.OK:
            self._publish_liveness(circle.circle_id, now_ms)
            await self._record_poll(circle.circle_id, read.status.value, now_ms)
            return read

        if not read.members:
            # Empty membership can signal a broken host, user agent or token. Publish age without
            # stamping success or the outage looks healthy.
            self._count("nora_presence_canary_total", reason="empty_circle")
            self._publish_liveness(circle.circle_id, now_ms)
            # Not `ok`: the read returned, and it is the breakage (the canary).
            await self._record_poll(circle.circle_id, "empty_circle", now_ms)
            return read

        moving = False
        owners: set[str] | None = set() if self._managed_accounts is not None else None
        if circle.circle_id not in self._seeded:
            # A restart must not forget who was locatable: the first read after it
            # records anyone it no longer lists as unavailable.
            self._seen.setdefault(circle.circle_id, set()).update(
                await self._store.locatable_members(circle_id=circle.circle_id),
            )
            self._seeded.add(circle.circle_id)
        expected = self._seen.get(circle.circle_id, set()) | set(circle.members.values())
        self._seen[circle.circle_id] = set()
        for member in read.members:
            self._count("nora_presence_member_states_total", wire_state=member.wire_state.value)
            if member.is_driving:
                moving = True
            try:
                await self._record(circle, member, now_ms=now_ms, owners=owners)
            except Exception:  # noqa: BLE001 — bounded source failure, no identifiers in logs
                self._observed_members.pop(circle.circle_id, None)
                self._seen[circle.circle_id] = expected
                await self._record_poll(circle.circle_id, "unavailable", now_ms)
                return CircleRead(ReadStatus.UNAVAILABLE, detail="identity unavailable")
        # Drive cadence from the driving flag because even parked phones receive fresh timestamps.
        self._still_cycles[circle.circle_id] = (
            0 if moving else self._still_cycles.get(circle.circle_id, 0) + 1
        )

        # A member the read no longer lists cannot be located: never "still there".
        for person_id in sorted(expected - self._seen[circle.circle_id]):
            await self._store.record_member_state(
                circle_id=circle.circle_id, person_id=person_id, state="unavailable",
                at_ms=now_ms,
            )

        # Places refresh AFTER a clean member read on purpose: a cycle that
        # could not even read members has no business spending a second call on
        # the same struggling account.
        await self._refresh_places(circle, now_ms=now_ms, owners=owners)

        self._last_success_ms[circle.circle_id] = now_ms
        self._publish_liveness(circle.circle_id, now_ms)
        await self._record_poll(circle.circle_id, ReadStatus.OK.value, now_ms)
        return read

    async def _record_poll(self, circle_id: str, outcome: str, now_ms: int) -> None:
        """Count failed source-health writes without interrupting the poll cycle."""
        annotate(**{"nora.outcome": outcome})
        if outcome != ReadStatus.OK.value:
            failed(outcome)
        if self._health_log is None:
            return
        try:
            # Bounded: a hung write must not stall the circle's cycle.
            ok = await asyncio.wait_for(
                self._health_log.record(
                    source="presence", scope=circle_id, event="poll", outcome=outcome,
                    at_ms=now_ms,
                ),
                timeout=HEALTH_WRITE_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — counted below; its text may name the circle
            log.error("presence poll health row not written: %s", type(exc).__name__)
            ok = False
        if not ok:
            failed("source_health_not_written")
            self._count("nora_errors_total", stage="source_health")

    async def _refresh_places(
        self, circle: CircleSpec, *, now_ms: int, owners: set[str] | None,
    ) -> None:
        """Refresh static places when due without raising. Cap exponential retries at one hour."""
        cid = circle.circle_id
        next_ok = self._places_fetched_ms.get(cid)
        # Member reads reset shared auth failures, so a places 403 could otherwise trigger login
        # every cycle. The client owns the ban alarm.
        next_retry = self._places_retry_ms.get(cid)
        due_after = max(x for x in (next_ok, next_retry) if x is not None) if (
            next_ok is not None or next_retry is not None
        ) else None
        if due_after is not None and now_ms < due_after:
            return
        if not await self._is_on():
            return
        read = await self._client.read_places(circle_id=cid, now_ms=now_ms)
        if not await self._is_on():
            return
        self._count(
            "nora_presence_place_reads_total", circle=cid, status=read.status.value,
        )
        if read.status is not ReadStatus.OK:
            self._places_failures[cid] = failures = self._places_failures.get(cid, 0) + 1
            backoff = min(self._cadence_seconds * (2**failures), MAX_BACKOFF_SECONDS)
            self._places_retry_ms[cid] = now_ms + int(backoff * 1000)
            return
        try:
            await self._store.replace_places(
                circle_id=cid, places=list(read.places), partial=read.partial,
                observed_persons=tuple(owners) if owners is not None else None,
            )
        except Exception:
            log.exception("places store failed for circle")
            failed("places_not_written")
            return
        self._places_failures.pop(cid, None)
        self._places_retry_ms.pop(cid, None)
        self._places_fetched_ms[cid] = now_ms + int(PLACES_REFRESH_SECONDS * 1000)
        log.info("places refreshed: %d for circle", len(read.places))

    def _observe(self, circle: CircleSpec, read: CircleRead, *, now_ms: int) -> None:
        ids = tuple(m.life360_id for m in read.members)
        if (read.status is not ReadStatus.OK or not ids
                or any(not i.strip() for i in ids) or len(set(ids)) != len(ids)):
            self._observed_members.pop(circle.circle_id, None)
            return
        previous = self._observed_members.get(circle.circle_id)
        if previous is not None and now_ms < previous[0]:
            return
        self._observed_members[circle.circle_id] = (now_ms, ids)

    async def _record(
        self, circle: CircleSpec, member: Member, *, now_ms: int, owners: set[str] | None = None,
    ) -> bool:
        if self._managed_accounts is not None:
            async with self._managed_accounts.recording(member.life360_id) as person_id:
                if owners is not None and person_id is not None:
                    owners.add(person_id)
                return await self._write(circle, member, person_id=person_id, now_ms=now_ms)
        return await self._write(circle, member,
            person_id=circle.person_id_for(member.life360_id), now_ms=now_ms)

    async def _write(
        self, circle: CircleSpec, member: Member, *, person_id: str | None, now_ms: int,
    ) -> bool:
        if person_id is None:
            return False
        self._seen.setdefault(circle.circle_id, set()).add(person_id)
        await self._store.record_member_state(
            circle_id=circle.circle_id, person_id=person_id, state=member.wire_state.value,
            at_ms=now_ms,
        )
        if not member.has_fix:
            # sharing_off / disconnected / no_fix: a KNOWN state, already counted.
            # No row — its state rides the metric and its last stored fix, never
            # a null-island row.
            return False
        # `has_fix` guarantees these three are not None; narrow explicitly rather
        # than asserting (S101 forbids `assert` in production code).
        ts_ms, lat, lng = member.ts_ms, member.lat, member.lng
        if ts_ms is None or lat is None or lng is None:
            return False
        # Keep Life360's address. Geocode missing addresses on demand to avoid paying for every fix.
        address = member.address
        fix = PresenceFix(
            circle_id=circle.circle_id,
            person_id=person_id,
            ts=ts_ms,
            lat=lat,
            lng=lng,
            wire_state=member.wire_state,
            recorded_at=now_ms,
            accuracy_m=member.accuracy_m,
            is_driving=member.is_driving,
            battery=member.battery,
            address=address,
            speed_kmh=member.speed_kmh,
            arrived_ms=member.arrived_ms,
        )
        try:
            written = await self._store.record_fix(fix=fix)
        except Exception:
            if self._managed_accounts is not None:
                raise RuntimeError("managed presence write is unavailable") from None
            # A store failure must not take the loop down; the next cycle retries.
            log.exception("presence record failed for %s", person_id)
            return False
        if written:
            self._count(
                "nora_presence_fixes_total",
                circle=circle.circle_id,
                wire_state=member.wire_state.value,
            )
        return written

    def _member_for(self, person_id: str) -> tuple[CircleSpec, str] | None:
        """Find a person's circle and member ID for refresh, or None if unmapped."""
        for circle in self._circles:
            for life360_id, pid in circle.members.items():
                if pid == person_id:
                    return circle, life360_id
        return None

    async def _request_refresh(
        self, person_id: str, *, now_ms: int,
    ) -> tuple[CircleSpec, str] | None:
        if self._managed_accounts is None:
            target = self._member_for(person_id)
            if target is not None:
                circle, member = target
                await self._client.request_location(circle_id=circle.circle_id, member_id=member)
            return target
        fresh = self._fresh_members(now_ms)
        members = tuple((circle.circle_id, member) for circle in self._circles
                        for member in fresh.get(circle.circle_id, ()))
        async with self._managed_accounts.refreshing(person_id, members) as current:
            if current is None:
                return None
            circle_id, member_id = current
            await self._client.request_location(circle_id=circle_id, member_id=member_id)
            return next(c for c in self._circles if c.circle_id == circle_id), member_id

    async def refresh_member(
        self, *, person_id: str, timeout_seconds: float, poll_interval: float = 2.0
    ) -> bool:
        """Ping and poll at bounded intervals through the normal write path. Respect auth backoff to
        avoid unpaced calls during bans. Return true only for a newer stored fix, otherwise false
        without raising."""
        if self._client.auth_failures > 0 or not await self._is_on():
            return False
        located = await self._request_refresh(person_id, now_ms=int(time.time() * 1000))
        if located is None:
            return False
        circle, member_id = located
        deadline = time.time() + timeout_seconds
        while await self._is_on():
            now_ms = int(time.time() * 1000)
            read = await self._client.read_circle(circle_id=circle.circle_id, now_ms=now_ms)
            if not await self._is_on():
                return False
            self._observe(circle, read, now_ms=now_ms)
            if read.status is not ReadStatus.OK:
                # A challenge may start after admission. Stop immediately and fall back to the
                # stored fix.
                return False
            member = next(
                (m for m in read.members if m.life360_id == member_id), None
            )
            if member is not None and await self._record(circle, member, now_ms=now_ms):
                return True
            if time.time() + poll_interval >= deadline:
                return False
            await asyncio.sleep(poll_interval)
        return False

    def sleep_seconds(self, circle_id: str) -> float:
        """Wait for the larger of adaptive cadence and exponential authentication backoff, capped
        hourly. Driving must never override ban protection."""
        # Cast powers because typeshed treats integer powers as Any. Clamp both exponents first:
        # after ~1024 still cycles float() overflows before min applies, outside _run_circle's
        # try, and would stop the whole collector.
        failures = min(self._client.auth_failures, _EXP_CAP)
        backoff = (
            min(self._cadence_seconds * float(2**failures), MAX_BACKOFF_SECONDS)
            if failures > 0
            else 0.0
        )
        still = min(self._still_cycles.get(circle_id, 0), _EXP_CAP)
        adaptive = (
            self._cadence_moving_seconds
            if still <= 0
            else min(
                self._cadence_moving_seconds * float(2**still),
                self._cadence_still_seconds,
            )
        )
        return max(adaptive, backoff)

    def _publish_liveness(self, circle_id: str, now_ms: int) -> None:
        """Age from last success or first attempt so persistent failures remain visible."""
        baseline = self._last_success_ms.get(circle_id) or self._first_seen_ms.get(circle_id)
        if baseline is None:
            return
        age = max(0.0, (now_ms - baseline) / 1000.0)
        if self._metrics is not None:
            self._metrics.gauge(
                "nora_presence_last_collection_age_seconds", age, circle=circle_id
            )

    def _count(self, name: str, **labels: object) -> None:
        if self._metrics is not None:
            self._metrics.inc(name, **labels)

    async def run(self) -> None:
        """One independent loop per circle, plus the periodic prune. Runs until
        cancelled."""
        # Reconcile subscriptions so adding/removing a circle also takes effect.
        tasks: dict[str, asyncio.Task[None]] = {}
        prune = asyncio.create_task(self._prune_loop())
        try:
            while True:
                current = {c.circle_id: c for c in self._circles}
                removed = [tasks.pop(cid) for cid in tuple(tasks) if cid not in current]
                for task in removed:
                    task.cancel()
                await asyncio.gather(*removed, return_exceptions=True)
                for cid, circle in current.items():
                    if cid not in tasks:
                        tasks[cid] = asyncio.create_task(self._run_circle(circle))
                # ponytail: one reconciliation per 3s for local identity edits;
                # use an event only if this small scan becomes material.
                await asyncio.sleep(3.0)
        finally:
            for task in (*tasks.values(), prune):
                task.cancel()
            await asyncio.gather(*tasks.values(), prune, return_exceptions=True)

    async def _run_circle(self, circle: CircleSpec) -> None:
        while True:
            current = next((c for c in self._circles if c.circle_id == circle.circle_id), None)
            if current is None:
                return
            circle = current
            now_ms = int(time.time() * 1000)
            try:
                with poll_span("presence.poll", **{"nora.presence.circle": circle.circle_id}):
                    await self.collect_once(circle, now_ms=now_ms)
            except Exception:
                # collect_once is documented never to raise; belt for braces so
                # one bad cycle never kills a circle's loop.
                log.exception("presence collect cycle failed for %s", circle.circle_id)
            await asyncio.sleep(self.sleep_seconds(circle.circle_id))

    async def _prune_loop(self) -> None:
        while True:
            await asyncio.sleep(PRUNE_INTERVAL_SECONDS)
            try:
                with poll_span("presence.prune"):
                    deleted = await self._store.prune(now_ms=int(time.time() * 1000))
                if deleted:
                    log.info("presence prune deleted %d fixes past retention", deleted)
            except Exception:
                log.exception("presence prune failed")
