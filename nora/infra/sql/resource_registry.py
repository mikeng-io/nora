"""Persist what the running Nora observed of a server's channels, and read it back: her own
registry after a restart, and a process that has no listing of its own while hers is fresh."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.infra.sql.schema_managed import (
    RESOURCE_CHANNEL_LISTING,
    RESOURCE_CHANNEL_OBSERVATION,
)

log = logging.getLogger(__name__)
_SQL_TIMEOUT_SECONDS = 5
#: How old a server's last whole listing may be and still say what its channels are. A stamp is
#: at most about 28 s old while Nora lists, 38 s while another server's read hangs.
LISTING_FRESH_SECONDS = 60.0
#: How often a listing that does not change is stamped again; Nora looks every 3 s.
LISTING_STAMP_SECONDS = 20.0


class SqlResourceRegistryStore:
    def __init__(self, engine: AsyncEngine, discovery: DiscoveredRooms) -> None:
        self._engine = engine
        self._discovery = discovery
        self._flush_lock = asyncio.Lock()
        #: The listing each server's stored stamp stands for, by the discovery's clock.
        self._stamped: dict[str, float] = {}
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
        stamps = self._stamps_due({row.guild_id for row in pending} | listings.keys())
        if not pending and not listings and not stamps:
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
                                "category": insert.excluded.category,
                            },
                        ),
                        [asdict(row) for row in pending],
                    )
                for guild_id, listed_at in stamps.items():
                    await conn.execute(_stamp(guild_id, self._discovery.clock() - listed_at))
        except (sa.exc.SQLAlchemyError, TimeoutError, OSError) as exc:
            self.write_failures += 1
            log.warning(
                "resource registry write unavailable (%s), failures=%d",
                type(exc).__name__, self.write_failures,
            )
            return
        self._discovery.saved(pending, listings)
        self._stamped.update(stamps)

    def _stamps_due(self, changed: Collection[str]) -> dict[str, float]:
        """Whole listings newer than their stored stamp, once it is old or their channels change."""
        due = {}
        for guild_id, listed_at in self._discovery.listed_at.items():
            newer = listed_at - self._stamped.get(guild_id, float("-inf"))
            if newer >= LISTING_STAMP_SECONDS or (newer > 0 and guild_id in changed):
                due[guild_id] = listed_at
        return due


def _stamp(guild_id: str, age_seconds: float) -> sa.Insert:
    """Store when the server was listed by the database's clock, the one every process shares."""
    listed_at = (sa.func.statement_timestamp(type_=sa.DateTime(timezone=True))
                 - timedelta(seconds=age_seconds))
    insert = pg_insert(RESOURCE_CHANNEL_LISTING).values(guild_id=guild_id, listed_at=listed_at)
    return insert.on_conflict_do_update(
        index_elements=[RESOURCE_CHANNEL_LISTING.c.guild_id],
        set_={"listed_at": insert.excluded.listed_at},
    )


class StoredChannelDirectory:
    """A `ChannelDirectory` over what the running Nora stored, for a process without the bridge. A
    server is None, never empty, unless her last whole listing of it is younger than the bound."""

    def __init__(
        self, engine: AsyncEngine, discovery: DiscoveredRooms, *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._engine, self._discovery, self._clock = engine, discovery, clock
        self._held: dict[str, tuple[float, Mapping[str, str]]] = {}
        self._rows: frozenset[ChannelObservation] = frozenset()
        self._unlisted = 0

    async def refresh(self, guild_ids: Collection[str]) -> None:
        """Read `guild_ids` as stored now. A read that fails changes nothing: what is held still
        ends at its bound."""
        asked = self._clock()
        try:
            stored = await self._read(guild_ids) if guild_ids else {}
        except (sa.exc.SQLAlchemyError, TimeoutError, OSError) as exc:
            log.warning("stored channel listing unavailable (%s)", type(exc).__name__)
            return
        # Retired rows too, so a room that is gone is told from one that never was.
        rows = frozenset(row for _, kept in stored.values() for row in kept)
        if rows != self._rows:
            self._rows = rows
            self._discovery.restore(rows)
        self._held = {
            guild_id: (asked + LISTING_FRESH_SECONDS - age,
                       {row.channel_id: row.name for row in kept if not row.retired})
            for guild_id, (age, kept) in stored.items()
        }
        self._say(len(set(guild_ids) - stored.keys()))

    async def _read(
        self, guild_ids: Iterable[str],
    ) -> dict[str, tuple[float, list[ChannelObservation]]]:
        """Each fresh server's age and channels, by one statement so they belong together."""
        listing, channel = RESOURCE_CHANNEL_LISTING.c, RESOURCE_CHANNEL_OBSERVATION.c
        age = sa.func.extract("epoch", sa.func.clock_timestamp() - listing.listed_at)
        query = (
            sa.select(sa.cast(age, sa.Float).label("age"), listing.guild_id.label("server"),
                      *RESOURCE_CHANNEL_OBSERVATION.c)
            .outerjoin_from(RESOURCE_CHANNEL_LISTING, RESOURCE_CHANNEL_OBSERVATION,
                            channel.guild_id == listing.guild_id)
            .where(listing.guild_id.in_(sorted(guild_ids)))
        )
        async with asyncio.timeout(_SQL_TIMEOUT_SECONDS), self._engine.connect() as conn:
            found = (await conn.execute(query)).all()
        stored: dict[str, tuple[float, list[ChannelObservation]]] = {}
        for seconds, server, *row in found:
            # The clock runs on between rows, so a server's first row decides for all of it.
            _, kept = stored.setdefault(server, (seconds, []))
            if row[0] is not None:
                kept.append(ChannelObservation(*row))
        # A stamp ahead of the clock says nothing of its age: the clock was set back.
        return {server: held for server, held in stored.items()
                if 0 <= held[0] < LISTING_FRESH_SECONDS}

    def _say(self, unlisted: int) -> None:
        """Log a change in how many servers have no fresh listing, naming none."""
        if unlisted > self._unlisted:
            log.warning("%d Discord server(s) without a fresh channel listing from the running "
                        "Nora; reads that need rooms are unavailable", unlisted)
        elif unlisted < self._unlisted and not unlisted:
            log.info("every Discord server has a fresh channel listing")
        self._unlisted = unlisted

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        until, channels = self._held.get(guild_id, (0.0, None))
        return channels if channels is not None and self._clock() < until else None

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        """None: the rows `refresh` restores already carry what Nora knew of them."""
        return None

    def listing_age(self, *, guild_id: str) -> float:
        return self._clock() + LISTING_FRESH_SECONDS - self._held[guild_id][0]

    def parent_channel(self, *, channel_id: str) -> str | None:
        """None: Nora stores no threads, so none is known here."""
        return None
