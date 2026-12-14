"""Cache descriptions by content and sticker identity. Keep ingestion available on cache
failures because frequent sightings can be described again.
"""

from __future__ import annotations

import logging
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.media import MediaBlob
from nora.infra.sql.schema import MEDIA_OBJECTS, STICKER_INDEX

log = logging.getLogger("nora.infra.sql.media_descriptions")


class SqlMediaDescriptionStore:
    """Satisfies `nora.domain.ports.MediaDescriptionStore`."""

    def __init__(self, engine: AsyncEngine, *, metrics: Any = None) -> None:
        """`metrics` is injected for `SqlRecordStore.__init__`'s reason; it
        counts the memory index's projection of a description."""
        self._engine = engine
        self._metrics = metrics

    async def resolve(self, *, platform: str, token: str) -> MediaBlob | None:
        stmt = sa.select(
            STICKER_INDEX.c.sha256, STICKER_INDEX.c.media_type, STICKER_INDEX.c.size,
        ).where(
            STICKER_INDEX.c.platform == platform,
            STICKER_INDEX.c.fetch_token == token,
        )
        try:
            async with self._engine.connect() as conn:
                row = (await conn.execute(stmt)).first()
        except Exception:
            log.exception("sticker_index read failed; treating as a miss")
            return None
        if row is None:
            return None
        return MediaBlob(sha256=row.sha256, media_type=row.media_type, size=row.size)

    async def describe(self, *, sha256: str) -> str | None:
        stmt = sa.select(MEDIA_OBJECTS.c.description).where(
            MEDIA_OBJECTS.c.sha256 == sha256
        )
        try:
            async with self._engine.connect() as conn:
                row = (await conn.execute(stmt)).first()
        except Exception:
            log.exception("media_objects read failed; treating as a miss")
            return None
        if row is None or not row.description:
            # Treat an empty description as a miss because custody can create the row before
            # vision runs. A hit would suppress all later attempts.
            return None
        return str(row.description)

    async def remember(
        self, *, platform: str, token: str, blob: MediaBlob,
        description: str, model: str,
    ) -> None:
        """Commit both levels together so a crash cannot leave a sticker pointing to missing
        text. Skip empty tokens because unrelated content-only writes would overwrite the same
        index row.
        """
        desc_insert = pg_insert(MEDIA_OBJECTS).values(
            sha256=blob.sha256, media_type=blob.media_type, size=blob.size,
            source="inbound", description=description, describe_model=model or None,
            provenance={}, created_at_ms=0,
        )
        desc_stmt = desc_insert.on_conflict_do_update(
            index_elements=[MEDIA_OBJECTS.c.sha256],
            # Preserve first-source provenance even when another model improves the description.
            set_={
                # Keep existing text on "" because ingest indexes stickers before comprehension.
                "description": sa.func.coalesce(
                    sa.func.nullif(desc_insert.excluded.description, ""),
                    MEDIA_OBJECTS.c.description,
                ),
                # Change the model only with the description because retaining one alone would
                # misattribute the text.
                "describe_model": sa.case(
                    (
                        desc_insert.excluded.description != "",
                        desc_insert.excluded.describe_model,
                    ),
                    else_=MEDIA_OBJECTS.c.describe_model,
                ),
            },
        )
        try:
            async with self._engine.begin() as conn:
                if token:
                    index_stmt = pg_insert(STICKER_INDEX).values(
                        platform=platform, fetch_token=token, sha256=blob.sha256,
                        media_type=blob.media_type, size=blob.size, hits=1,
                    )
                    index_stmt = index_stmt.on_conflict_do_update(
                        index_elements=[STICKER_INDEX.c.platform, STICKER_INDEX.c.fetch_token],
                        # Update hash, type and size together because mixing fields from
                        # different writes would describe the wrong blob.
                        set_={
                            "sha256": index_stmt.excluded.sha256,
                            "media_type": index_stmt.excluded.media_type,
                            "size": index_stmt.excluded.size,
                            "last_seen": sa.text("now()"),
                            "hits": STICKER_INDEX.c.hits + 1,
                        },
                    )
                    await conn.execute(index_stmt)
                await conn.execute(desc_stmt)
        except Exception:
            # The caller already has a usable description and nothing to do
            # differently. Losing the cache row costs one re-description on the
            # next sighting; raising here would cost the message.
            log.exception("media dedup write failed; the description is not cached")
