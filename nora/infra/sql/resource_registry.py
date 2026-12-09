"""Read and persist observations for the main process's registry."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.infra.sql.schema_managed import RESOURCE_CHANNEL_OBSERVATION

log = logging.getLogger(__name__)
_SQL_TIMEOUT_SECONDS = 5


class SqlResourceRegistryStore:
    def __init__(self, engine: AsyncEngine, discovery: DiscoveredRooms) -> None:
        self._engine = engine
        self._discovery = discovery
        self._flush_lock = asyncio.Lock()
        self.write_failures = 0

    async def hydrate(self) -> None:
        """Seed the current record when SQL is readable."""
        query = sa.select(RESOURCE_CHANNEL_OBSERVATION)
        try:
            async with asyncio.timeout(_SQL_TIMEOUT_SECONDS), self._engine.connect() as conn:
                rows = (await conn.execute(query)).mappings().all()
        except (sa.exc.SQLAlchemyError, TimeoutError, OSError) as exc:
            log.warning("resource registry startup read unavailable (%s)", type(exc).__name__)
            return
        self._discovery.restore(ChannelObservation(**row) for row in rows)

    async def flush(self) -> None:
        """Write changed observations, keeping unacknowledged changes pending."""
        async with self._flush_lock:
            await self._flush_pending()

    async def _flush_pending(self) -> None:
        pending, listings = self._discovery.pending()
        if not pending and not listings:
            return
        table = RESOURCE_CHANNEL_OBSERVATION
        insert = pg_insert(RESOURCE_CHANNEL_OBSERVATION)
        try:
            async with asyncio.timeout(_SQL_TIMEOUT_SECONDS), self._engine.begin() as conn:
                # A complete listing can retire rows even when startup could not load them.
                for guild_id, channel_ids in listings.items():
                    await conn.execute(
                        sa.update(RESOURCE_CHANNEL_OBSERVATION).where(
                            table.c.guild_id == guild_id,
                            table.c.channel_id.not_in(channel_ids),
                            table.c.retired.is_(False),
                        ).values(retired=True)
                    )
                if pending:
                    await conn.execute(
                        insert.on_conflict_do_update(
                            index_elements=[table.c.guild_id, table.c.channel_id],
                            set_={
                                "name": insert.excluded.name,
                                "retired": insert.excluded.retired,
                                "registered": insert.excluded.registered,
                            },
                        ),
                        [asdict(row) for row in pending],
                    )
        except (sa.exc.SQLAlchemyError, TimeoutError, OSError) as exc:
            self.write_failures += 1
            log.warning(
                "resource registry write unavailable (%s), failures=%d",
                type(exc).__name__, self.write_failures,
            )
            return
        self._discovery.saved(pending, listings)
