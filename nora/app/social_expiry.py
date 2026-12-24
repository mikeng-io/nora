"""Expire story bytes after perception and embedding or at the hard bound, preserving shared bytes
and derived records. Check recent puts atomically with removal to protect writers whose rows have
yet to land. Tombstone only confirmed deletion or absence so a restart between removal and recording
can recover."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta

from nora.domain.ports import BlobStore
from nora.domain.social_stream import ByteDeletionReason, bytes_due
from nora.infra.sql.social_stream import ExpiringFrame, SqlSocialStreamStore
from nora.obs.metrics import Metrics
from nora.obs.tracing import poll_span

log = logging.getLogger("nora.app.social_expiry")

#: Bytes put this recently are kept: the row naming them may not be written
#: yet. Ingest writes its row within seconds of the `put`.
PUT_GRACE_SECONDS = 3600.0


#: Of these `(network, item_id)` frames, the ones whose embedding is settled.
#: None means no index reads them, so no frame is embedded and each waits for
#: the hard limit.
EmbeddedFrames = Callable[[Sequence[tuple[str, str]]], Awaitable[set[tuple[str, str]]]]


class StoryMediaExpiry:
    def __init__(
        self,
        *,
        store: SqlSocialStreamStore,
        blobs: BlobStore,
        keep_days: int,
        max_days: int,
        tick_seconds: float,
        metrics: Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        embedded: EmbeddedFrames | None = None,
    ) -> None:
        self._store = store
        self._embedded = embedded
        self._blobs = blobs
        self._keep_days = keep_days
        self._max_days = max_days
        self._tick_seconds = tick_seconds
        self._metrics = metrics
        self._clock = clock
        self._sleep = sleep

    async def run(self) -> None:
        log.info(
            "story media expiry started: bytes kept %d days past expiry once embedded, "
            "%d at most", self._keep_days, self._max_days,
        )
        while True:
            await self._sleep(self._tick_seconds)
            try:
                with poll_span("social.expire"):
                    await self.tick()
            except Exception:
                log.exception("story media expiry tick failed")
                self._metrics.inc("nora_errors_total", stage="social_story_expiry")

    async def tick(self) -> None:
        """Delete the bytes of every story frame past its bound, and tombstone
        them."""
        now = self._clock()
        frames = await self._store.frames_past_bound(
            before=now - timedelta(days=self._keep_days),
        )
        done: set[tuple[str, str]] = set()
        if self._embedded is not None:
            # Asked only for perceived frames: an unperceived one waits for
            # the hard limit whatever the index holds.
            asked = [(f.network, f.item_id) for f in frames if f.perceived]
            if asked:
                done = await self._embedded(asked)
        due: list[tuple[ExpiringFrame, ByteDeletionReason, bool]] = []
        for frame in frames:
            embedded = (frame.network, frame.item_id) in done
            reason = bytes_due(
                expires_at=frame.expires_at, now=now, perceived=frame.perceived,
                embedded=embedded, keep_days=self._keep_days, max_days=self._max_days,
            )
            if reason is not None:
                due.append((frame, reason, embedded))
        if not due:
            return
        reasons: dict[str, ByteDeletionReason] = {}
        for frame, reason, _ in due:
            for sha in frame.media:
                reasons.setdefault(sha, reason)
        letting_go = [(f.network, f.item_id) for f, _, _ in due]
        went: set[str] = set()
        for sha, reason in reasons.items():
            if await self._delete(sha, reason, letting_go):
                went.add(sha)
        for frame, reason, embedded in due:
            if reason == "hard_limit" and not embedded and went.intersection(frame.media):
                self._metrics.inc("nora_social_story_unembedded_total")

    async def _delete(
        self, sha: str, reason: ByteDeletionReason, letting_go: list[tuple[str, str]],
    ) -> bool:
        """Tombstone only after confirming unshared bytes are gone."""
        if await self._store.held_elsewhere(shas=[sha], letting_go=letting_go):
            return False
        # Before the deletion: a row recorded after this instant may have
        # stored the bytes again, and the tombstone must not cover it.
        deleted_at = await self._store.now()
        try:
            done = await self._blobs.delete(key=sha, idle_seconds=PUT_GRACE_SECONDS)
        except Exception:
            log.exception("story media expiry: the blob store refused a deletion")
            self._metrics.inc("nora_errors_total", stage="social_story_expiry")
            return False
        if done == "kept":
            return False
        await self._store.record_tombstone(sha256=sha, reason=reason, deleted_at=deleted_at)
        self._metrics.inc("nora_social_story_bytes_deleted_total", reason=reason)
        return True
