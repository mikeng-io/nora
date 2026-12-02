"""`StoryMediaExpiry` — a story frame's bytes deleted at their bound
(docs/design/cognition/loop.md ; docs/design/cognition/loop.md).

**What goes, and when** (`nora.domain.social_stream.bytes_due`). Only a story
frame's media bytes: a post's and a reel's are never read here. They go
`[social] story_media_keep_days` after the frame's `expires_at` once its
perception and its embedding both exist, or `story_media_keep_max_days` after
it whatever exists; the frame then stays unembedded, which is counted, not an
error. The rows, the description perception wrote (`media_objects`) and any
vector stay.

**What is shared stays.** One address can be named by many rows: a frame a
member also sent to a room, a post that repeats it, the computer audit. Bytes
go only when nothing names them but the frames being let go in the same pass
(`nora.infra.sql.blob_refs.held_elsewhere`), asked again for each address
just before its deletion; a frame whose bytes are held elsewhere is asked
again on the next tick.

**A writer between the check and the deletion.** A room message carrying the
same bytes stores them (`put`) before it writes the row naming them, so a
check can see no row while the bytes are already promised. `BlobStore.delete`
therefore keeps bytes put within `PUT_GRACE_SECONDS` by the store's own clock,
a `put` of bytes already held counting as a put, and the check and the
removal are one step against `put` in each store. A writer whose row lands
more than an hour after its `put` is the ceiling of this.

**Delete, then tombstone.** The tombstone is written only once the store
confirms the bytes are gone: `deleted`, or `absent` (a restart between the two
finds the frame again and its deletion answers that). Bytes it kept, or a
deletion that failed, write nothing and are tried on the next tick. A
tombstone is about the rows recorded before its `deleted_at`, read off the
database's clock before the deletion: bytes stored again afterwards (a member
posts the same picture) belong to the new rows, and a story frame
recorded since is deleted at its own bound. Every fact the pass decides on is
a row, so a restart neither deletes twice nor misses a frame whose bound
passed while it was down.

Off unless `[social] story_expiry_enabled`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from opentelemetry.metrics import get_meter

from nora.domain.ports import BlobStore
from nora.domain.social_stream import ByteDeletionReason, bytes_due
from nora.infra.sql.social_stream import ExpiringFrame, SqlSocialStreamStore
from nora.obs.logging import STAGE_UNAVAILABLE

_meter = get_meter(__name__)
_SOCIAL_STORY_BYTES_DELETED = _meter.create_counter("nora.social.story.bytes.deleted")
_SOCIAL_STORY_UNEMBEDDED = _meter.create_counter("nora.social.story.unembedded")


log = logging.getLogger("nora.app.social_expiry")

#: Bytes put this recently are kept: the row naming them may not be written
#: yet. Ingest writes its row within seconds of the `put`.
PUT_GRACE_SECONDS = 3600.0


#: The memory index's answer: of these `(network, item_id)` frames, the ones
#: whose every medium is embedded or given up on. None means no index reads
#: them, so no frame is embedded and each waits for the hard limit.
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
        metrics: Any,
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
                await self.tick()
            except Exception:
                log.exception("story media expiry tick failed")
                STAGE_UNAVAILABLE.add(1, {"stage": 'social_story_expiry'})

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
                _SOCIAL_STORY_UNEMBEDDED.add(1)

    async def _delete(
        self, sha: str, reason: ByteDeletionReason, letting_go: list[tuple[str, str]],
    ) -> bool:
        """Delete one address's bytes, if nothing else names them, and
        tombstone it once the store confirms they are gone; True when this
        tick wrote its tombstone."""
        if await self._store.held_elsewhere(shas=[sha], letting_go=letting_go):
            return False
        # Before the deletion: a row recorded after this instant may have
        # stored the bytes again, and the tombstone must not cover it.
        deleted_at = await self._store.now()
        try:
            done = await self._blobs.delete(key=sha, idle_seconds=PUT_GRACE_SECONDS)
        except Exception:
            log.exception("story media expiry: the blob store refused a deletion")
            STAGE_UNAVAILABLE.add(1, {"stage": 'social_story_expiry'})
            return False
        if done == "kept":
            return False
        await self._store.record_tombstone(sha256=sha, reason=reason, deleted_at=deleted_at)
        _SOCIAL_STORY_BYTES_DELETED.add(1, {"reason": reason})
        return True
