"""Check sticker identity before fetching so repeat sightings cost no platform call. Remember only
successful custody or later hits would promise absent bytes. Share concurrent fetches and always
release waiters so a failed read cannot stall future sightings."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from nora.domain.media import MediaBlob, MediaRef, resolve_media_type, sniff_media_type
from nora.domain.ports import (
    BlobStore,
    MediaDescriptionStore,
    MediaSource,
)

log = logging.getLogger("nora.ingest.stickers")


@dataclass(frozen=True)
class StickerOutcome:
    """Distinguish identity hits, content hits and misses from the custody outcome."""

    blob: MediaBlob | None
    level: str = "none"
    reason: str = ""


class StickerReader:
    """Share the in-flight map across the process to deduplicate concurrent sightings."""

    def __init__(
        self,
        *,
        blobs: BlobStore,
        descriptions: MediaDescriptionStore,
        metrics: Any,
    ) -> None:
        self._blobs = blobs
        self._descriptions = descriptions
        self._metrics = metrics
        # Per-instance, not module-level — the test-seam policy's whole point:
        # a module-level singleton would let one test's in-flight sticker leak
        # into the next test's reader.
        self._inflight: dict[tuple[str, str], asyncio.Future[StickerOutcome]] = {}

    async def read(
        self, *, platform: str, ref: MediaRef, source: MediaSource
    ) -> StickerOutcome:
        """Total: never raises, never leaks the in-flight entry it registers."""
        key = (platform, ref.fetch_token)
        existing = self._inflight.get(key)
        if existing is not None:
            # A second sighting of a sticker already being read. Awaiting the
            # winner is not merely an optimisation: two concurrent `remember`
            # calls for one identity would race on the same row.
            return await existing
        future: asyncio.Future[StickerOutcome] = (
            asyncio.get_running_loop().create_future()
        )
        self._inflight[key] = future
        try:
            # Let cancellation escape the inner error handler while the outer cleanup releases
            # waiters.
            try:
                outcome = await self._read(platform=platform, ref=ref, source=source)
            except Exception:
                # Total, like every ingest collaborator: a sticker must never
                # cost the message. The waiters get the same honest answer.
                log.exception("sticker read raised; degrading to unavailable")
                outcome = StickerOutcome(blob=None, reason="error")
            future.set_result(outcome)
        finally:
            # Cleaned up on EVERY path — success, the caught-exception
            # degrade, and cancellation alike.
            del self._inflight[key]
            if not future.done():
                # Resolve a cancelled producer's future so waiting callers cannot hang.
                future.set_result(StickerOutcome(blob=None, reason="cancelled"))
        return await future

    async def _read(
        self, *, platform: str, ref: MediaRef, source: MediaSource
    ) -> StickerOutcome:
        # LEVEL 1 — identity. Known at parse time, so a hit costs no RPC at all.
        known = await self._descriptions.resolve(platform=platform, token=ref.fetch_token)
        data: bytes | None = None
        if known is not None:
            blob, level = known, "identity"
        else:
            fetched = await source.fetch(ref=ref)
            if not fetched.available:
                return StickerOutcome(blob=None, reason=fetched.reason or "unavailable")
            # Sniff bytes when Signal omits sticker content type and no filename supplies it.
            declared = resolve_media_type(declared=ref.media_type, filename=ref.filename)
            media_type = sniff_media_type(fetched.data) or declared
            # Hash published pack art unchanged because it has no personal photo metadata.
            # Re-encoding varies with Pillow versions and discards animation frames.
            data = fetched.data
            try:
                sha256 = await self._blobs.put(data=data)
            except Exception:
                log.exception("blob store refused a sticker; recording without custody")
                return StickerOutcome(blob=None, reason="store_failed")
            blob, level = (
                MediaBlob(sha256=sha256, media_type=media_type, size=len(data)),
                "content",
            )

        # Skip identity writes on hits because the row already points at the resolved blob. An
        # empty description indexes identity only; `remember` keeps any description already there.
        if level == "content":
            await self._descriptions.remember(
                platform=platform, token=ref.fetch_token, blob=blob,
                description="", model="",
            )
        elif data is None:
            # Verify custody on identity hits because a handle promises retrievable bytes even when
            # nothing was fetched.
            try:
                held = await self._blobs.get(key=blob.sha256)
            except Exception:
                log.exception("could not open a held sticker blob")
                held = None
            if not held:
                return StickerOutcome(blob=None, reason="blob_missing")
        return StickerOutcome(blob=blob, level=level)
