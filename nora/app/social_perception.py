"""Run perception separately so vision failures cannot delay polling. Give the describer system
facts only, excluding captions. Require budget in every applicable unit using the cognition
timezone. Backfill may use half the remainder after poll results. Durable usage survives restarts.
Never retry terminal failures."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, tzinfo
from typing import Protocol

from nora.domain.media import MediaBlob, MediaObject
from nora.domain.ports import MediaObjectStore
from nora.domain.social_stream import (
    MAX_PERCEPTION_ATTEMPTS,
    PARTLY_READ,
    PerceptionOutcome,
    is_terminal,
    made_no_call,
    perception_allowance,
    perception_context,
    vision_calls,
)
from nora.infra.sql.social_stream import SqlSocialStreamStore, Unperceived
from nora.ingest.comprehension import MediaComprehension, Perceived, Subject
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, poll_span

log = logging.getLogger("nora.app.social_perception")

#: The labels a social item's media is read under; anything else is a file
#: nothing here reads.
_READ_TOPS = ("image", "video")


class Naming(Protocol):
    """Names the members an item shows. Never raises, and ends within its own bounded time."""

    async def beside_reading(self, network: str, item_id: str) -> str | None: ...


class SocialPerception:
    def __init__(
        self,
        *,
        store: SqlSocialStreamStore,
        media_objects: MediaObjectStore,
        comprehension: MediaComprehension | None,
        units_of: Callable[[str], Awaitable[tuple[str, ...]]],
        daily_cap: int,
        tz: tzinfo,
        chunk_seconds: int,
        chunk_max: int,
        tick_seconds: float,
        metrics: Metrics,
        naming: Naming | None = None,
        batch: int = 50,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._media_objects = media_objects
        self._comprehension = comprehension
        self._units_of = units_of
        self._cap = daily_cap
        self._tz = tz
        self._chunk_seconds = chunk_seconds
        self._chunk_max = chunk_max
        self._tick_seconds = tick_seconds
        self._metrics = metrics
        self._naming = naming
        self._batch = batch
        self._clock = clock
        self._sleep = sleep

    async def run(self) -> None:
        log.info("social perception started: tick every %.0fs", self._tick_seconds)
        while True:
            await self._sleep(self._tick_seconds)
            try:
                with poll_span("social.perceive", **{TRACE_KIND: "generation"}):
                    await self.tick()
            except Exception:
                log.exception("social perception tick failed")
                self._metrics.inc("nora_errors_total", stage="social_perception")

    async def tick(self) -> None:
        """Perceive what is due today."""
        if self._comprehension is not None:
            await self._perceive(self._comprehension)

    # -- perception ------------------------------------------------------------

    def _day_start(self, now: datetime) -> datetime:
        local = now.astimezone(self._tz)
        return datetime(local.year, local.month, local.day, tzinfo=self._tz)

    async def _perceive(self, comprehension: MediaComprehension) -> None:
        now = self._clock()
        since = self._day_start(now)
        items = await self._store.unperceived(since=since, limit=self._batch)
        if not items:
            return
        found = await self._media_objects.lookup(
            sha256s=tuple(sha for item in items for sha in item.media),
        )
        if not found.available:
            # Without the index the media's type is unknown, and reading
            # unknown bytes would claim nothing is in them. Next tick.
            log.warning("social perception: the media index is unreadable; nothing read")
            return
        used = await self._store.perception_used(since=since)
        for item in items:
            if not await self._may_read(item):
                continue
            units = await self._units_of(item.person)
            if item.expired:
                # Its bytes went at the story bound before any read landed:
                # nothing is left to read, and no day changes that.
                await self._settle(item, units, "failed", 0, now, "expired")
                continue
            objs = [found.objects.get(sha) for sha in item.media]
            cost = sum(self._calls_at_most(obj) for obj in objs)
            if not units or any(
                perception_allowance(
                    cap=self._cap, poll_used=used.get(u, {}).get("poll", 0),
                    backfill_used=used.get(u, {}).get("backfill", 0), origin=item.origin,
                ) < cost
                for u in units
            ):
                await self._settle(item, units, "capped", 0, now, "cap")
                continue
            context = perception_context(
                network=item.network, kind=item.kind, collab=item.collab,
                taken_at=item.taken_at, tz=self._tz,
            )
            # Both before the item is recorded and raised, so the pass that looks at it has the
            # names; naming never raises and ends within its own time.
            reads, faces = await asyncio.gather(
                self._read_all(comprehension, item, objs, context), self._faces(item))
            calls = await self._spent(reads, objs, item.media)
            outcome, reason = self._outcome(reads, item.failures)
            await self._settle(item, units, outcome, calls, now, reason, faces)
            for u in units:
                spent = used.setdefault(u, {})
                spent[item.origin] = spent.get(item.origin, 0) + calls

    async def _may_read(self, item: Unperceived) -> bool:
        """Asked right before each item: a batch takes minutes, and a no holds at once."""
        # An item left out here is not settled: it is listed again once its poster allows it.
        try:
            return await self._store.still_readable(
                network=item.network, item_id=item.item_id, person=item.person)
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.warning("social perception: a poster's choice was not read: %s",
                        type(exc).__name__)
            return False

    def _calls_at_most(self, obj: MediaObject | None) -> int:
        """What reading one medium may cost, before it is read."""
        if obj is None:
            return 0
        duration = (obj.provenance or {}).get("duration_seconds")
        return vision_calls(
            top=obj.media_type.partition("/")[0].lower(),
            duration_seconds=float(duration) if isinstance(duration, int | float) else None,
            chunk_seconds=self._chunk_seconds, chunk_max=self._chunk_max,
        )

    async def _spent(
        self, reads: list[Perceived], objs: list[MediaObject | None], shas: tuple[str, ...],
    ) -> int:
        """Count video windows plus text when recorded, otherwise estimate. No call costs zero."""
        spent = 0
        landed = await self._media_objects.lookup(sha256s=shas)
        for read, obj, sha in zip(reads, objs, shas, strict=True):
            if made_no_call(read.reason) or read.status == "nothing_found":
                continue
            row = landed.objects.get(sha) if landed.available else None
            windows = (row.provenance or {}).get("video_windows_cut") if row is not None else None
            if read.status == "ok" and isinstance(windows, int):
                spent += windows + 1
            else:
                spent += self._calls_at_most(obj)
        return spent

    @staticmethod
    def _outcome(reads: list[Perceived], failures: int) -> tuple[PerceptionOutcome, str]:
        """Keep transient failures unavailable until the attempt limit is reached."""
        partly = PARTLY_READ if any(r.status == "ok" for r in reads) else ""
        passing = [r for r in reads if r.status == "unavailable" and not is_terminal(r.reason)]
        if passing:
            if failures + 1 >= MAX_PERCEPTION_ATTEMPTS:
                return "failed", f"{partly}attempts"
            return "unavailable", partly + passing[0].reason
        lasting = [r for r in reads if r.status == "unavailable"]
        if lasting:
            return "failed", partly + lasting[0].reason
        if any(r.status == "ok" for r in reads):
            return "ok", ""
        return "nothing_found", reads[0].reason if reads else ""

    async def _faces(self, item: Unperceived) -> str | None:
        """What looking for the people of the item came to; None where nobody looks."""
        return None if self._naming is None else await self._naming.beside_reading(
            item.network, item.item_id)

    async def _read_all(
        self, comprehension: MediaComprehension, item: Unperceived,
        objs: list[MediaObject | None], context: str,
    ) -> list[Perceived]:
        return [
            await self._read(comprehension, item, obj, sha, context)
            for sha, obj in zip(item.media, objs, strict=True)
        ]

    async def _read(
        self, comprehension: MediaComprehension, item: Unperceived,
        obj: MediaObject | None, sha256: str, context: str,
    ) -> Perceived:
        if obj is None:
            # Missing index metadata leaves the media type unknown even when custody holds bytes.
            return Perceived("unavailable", "no_index")
        top = obj.media_type.partition("/")[0].lower()
        return await comprehension.perceive(
            subject=Subject(
                blob=MediaBlob(sha256=sha256, media_type=obj.media_type, size=obj.size),
                label=top if top in _READ_TOPS else "file",
            ),
            platform=item.network, context=context,
        )

    async def _settle(
        self, item: Unperceived, units: tuple[str, ...], outcome: PerceptionOutcome,
        calls: int, now: datetime, reason: str, faces: str | None = None,
    ) -> None:
        await self._store.record_perception(
            network=item.network, item_id=item.item_id, person=item.person, units=units,
            origin=item.origin, outcome=outcome, calls=calls, at=now, reason=reason or None,
            faces=faces,
        )
        self._metrics.inc("nora_perception_total", source="social", outcome=outcome)
