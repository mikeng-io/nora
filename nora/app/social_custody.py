"""Keep the pictures and videos of recorded social items: at an item's recording, and once more
for an item recorded without any while its source still shows it. A failure never costs the item."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from datetime import datetime

from nora.domain.media import SOCIAL_MEDIA_SOURCE, MediaObject, MediaRef, ground_media_type
from nora.domain.ports import BlobStore, MediaObjectStore, MediaSource
from nora.domain.social_stream import CUSTODY_OUTCOMES, CustodyOutcome, SocialItem
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.obs.metrics import Metrics

log = logging.getLogger("nora.app.social_custody")

#: Items in a row that had media and kept none, before the log says so.
MISSES_TO_REPORT = 3


class SocialCustody:
    """`media` fetches the public address a feed gave, never a bridge's attachment key."""

    def __init__(
        self, *, network: str, store: SqlSocialStreamStore, metrics: Metrics,
        media: MediaSource | None, blobs: BlobStore | None,
        media_objects: MediaObjectStore | None,
    ) -> None:
        self._network = network
        self._store = store
        self._metrics = metrics
        self._media = media
        self._blobs = blobs
        self._media_objects = media_objects
        self._missed = 0
        # ponytail: a restart allows one more try; a stored attempt needs a column.
        self._retried: set[str] = set()

    async def owed(self, item_ids: Collection[str]) -> frozenset[str]:
        """The recorded items among `item_ids` that have no file and were not tried again."""
        untried = sorted(set(item_ids) - self._retried)
        if self._media is None or self._blobs is None or not untried:
            return frozenset()
        try:
            return await self._store.without_file(network=self._network, item_ids=untried)
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.warning("social custody: owed files were not read: %s", type(exc).__name__)
            return frozenset()

    async def catch_up(self, items: Sequence[SocialItem], now: datetime) -> None:
        """Try the owed files of a read's items once more, at the addresses it gave."""
        showing = {item.item_id: item for item in items if item.media}
        for item_id in sorted(await self.owed(showing)):
            self._retried.add(item_id)
            if media_ref := await self.keep(showing[item_id], now):
                await self._store.fill_media(
                    network=self._network, item_id=item_id, media_ref=media_ref,
                )

    async def keep(self, item: SocialItem, now: datetime) -> str | None:
        """Return comma-separated custody addresses or None when no media was kept."""
        if self._media is None or self._blobs is None:
            for _ in item.media:
                self._count("not_configured")
            return None
        kept: list[str] = []
        reason: CustodyOutcome = "stored"
        for media in item.media:
            declared = f"{media.kind}/*"
            got = await self._media.fetch(ref=MediaRef(
                platform_id=item.item_id, media_type=declared,
                fetch_token=f"attachment:{media.url}",
            ))
            if not got.available:
                reason = got.reason if got.reason in CUSTODY_OUTCOMES \
                    else "unreachable"  # type: ignore[assignment]
                self._count(reason)
                continue
            try:
                sha256 = await self._blobs.put(data=got.data)
            except Exception:
                log.exception("social custody: the blob store refused an item's media")
                reason = "store_failed"
                self._count(reason)
                continue
            if self._media_objects is not None:
                try:
                    await self._media_objects.save(obj=MediaObject(
                        sha256=sha256,
                        media_type=ground_media_type(declared=declared, data=got.data),
                        size=len(got.data), source=SOCIAL_MEDIA_SOURCE, description="",
                        provenance={
                            "network": item.network, "item_id": item.item_id,
                            "kind": item.kind,
                            # What a video's perception will cost is read off
                            # its length (`nora.app.social_perception`).
                            **({"duration_seconds": media.duration_seconds}
                               if media.duration_seconds is not None else {}),
                        },
                        created_at_ms=int(now.timestamp() * 1000),
                    ))
                except Exception:
                    # The bytes are kept; only the index entry is lost.
                    log.exception("social custody: media_objects save failed")
            kept.append(sha256)
            self._count("stored")
        if item.media:
            self._report(kept=bool(kept), reason=reason)
        return ",".join(kept) or None

    def _report(self, *, kept: bool, reason: CustodyOutcome) -> None:
        """Say once per run of misses that files are no longer kept, and why the last was not."""
        self._missed = 0 if kept else self._missed + 1
        if self._missed == MISSES_TO_REPORT:
            log.error(
                "social custody: the last %d %s items were recorded without their pictures or "
                "videos: %s", self._missed, self._network, reason,
            )

    def _count(self, outcome: CustodyOutcome) -> None:
        self._metrics.inc("nora_social_custody_total", network=self._network, outcome=outcome)
