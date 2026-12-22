"""The public API door as the running Nora serves it, when `[api.public]` `served_by` is "nora".

She hands in what she holds, of which the door uses a few permits at once; its readers get a small
engine of their own. A door that cannot open leaves her running and says why once. Her health
listener speaks for her: this door serves no `/live` or `/ready`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from nora.app.composition import wall_clock
from nora.app.door_share import PERMITS, Share
from nora.app.public_door import (
    DoorParts,
    PublicDoorError,
    SharedParts,
    close_each,
    door_engine,
    door_settings,
    open_door_parts,
    public_door,
    refuse_connections,
)
from nora.obs.health import serve

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.public_door_nora")

#: How long opening the door may delay her start: its change listener's first connection is
#: awaited, so a database slow to answer would hold her start for that listener's own 5 s.
OPEN_SECONDS = 3.0
#: How long her stop waits for the door's streams and requests to end.
CLOSE_SECONDS = 5.0
#: How long her stop waits for each of the door's own parts after that.
FINISH_SECONDS = 2.0


@dataclass
class NoraDoor:
    """The open door: its listener, the parts built for it and its own engine."""

    runner: web.AppRunner
    parts: DoorParts
    engine: AsyncEngine
    close_seconds: float = CLOSE_SECONDS

    @property
    def port(self) -> int:
        return int(self.runner.addresses[0][1])

    async def aclose(self) -> None:
        """Close the streams with the listener, then what was built for the door, then its
        engine, each within its limit; nothing Nora handed in."""
        # Each failure is logged by its class; Nora's own closing goes on.
        with contextlib.suppress(PublicDoorError):
            await close_each((self._stop_listening, self._close_parts, self._dispose))
        log.info("public api door closed")

    async def _stop_listening(self) -> None:
        async with asyncio.timeout(self.close_seconds):
            await self.runner.cleanup()

    async def _close_parts(self) -> None:
        async with asyncio.timeout(FINISH_SECONDS):
            await self.parts.aclose()

    async def _dispose(self) -> None:
        # A handler still running after the listener's limit opens no connection again.
        refuse_connections(self.engine)
        async with asyncio.timeout(FINISH_SECONDS):
            await self.engine.dispose()


async def open_public_door(cfg: Config, deps: Any, *, driven: bool) -> NoraDoor | None:
    """Open the door when `served_by` is "nora", within `OPEN_SECONDS`; any failure leaves it
    closed and her running. A driven or replayed Nora never opens it."""
    if cfg.api.public.served_by != "nora":
        log.info('public api door not opened here: [api.public] served_by is "%s"',
                 cfg.api.public.served_by)
        return None
    if driven or deps.clock is not wall_clock:
        log.info("public api door not opened: this Nora is driven or replayed")
        return None
    try:
        door, database_url = door_settings(cfg, "nora")
    except PublicDoorError as exc:
        log.error("public api door not opened: %s", exc)
        return None
    engine: AsyncEngine | None = None
    try:
        async with asyncio.timeout(OPEN_SECONDS) as limit:
            engine = door_engine(database_url, door)
            return await _serve(cfg, deps, engine, database_url)
    except BaseException as exc:
        if engine is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(FINISH_SECONDS):
                    await engine.dispose()
        if not isinstance(exc, Exception):
            raise  # a cancel, as her start is stopped: what was built is closed
        if limit.expired():
            log.error("public api door not opened: opening took over %s s", OPEN_SECONDS)
        elif isinstance(exc, OSError):
            log.error("public api door not opened on port %s: %s", door.port, exc.strerror)
        elif isinstance(exc, PublicDoorError):
            log.error("public api door not opened: %s", exc)
        else:  # its words may name a host or a key
            log.error("public api door not opened: a part failed (%s)", type(exc).__name__)
        return None


async def _serve(cfg: Config, deps: Any, engine: AsyncEngine, database_url: str) -> NoraDoor:
    door = cfg.api.public
    shared = SharedParts(
        managed=deps.managed_services, doctrine=deps.doctrine_store, blobs=deps.blobs,
        metrics=deps.metrics, records=deps.audit,
        share=Share(permits=PERMITS, wait_seconds=door.statement_timeout_seconds),
    )
    parts = await open_door_parts(cfg, engine, policy=deps.config_reload.policy,
                                  database_url=database_url, shared=shared)
    try:
        # Her composition always builds the work runner, with the portal's turns: only a Nora
        # composed without one would leave a message here unanswered.
        app = public_door(parts, portal_answered=deps.bridge_runtime is not None)
        runner = await serve(app, door.port, host=door.host)
    except BaseException:
        with contextlib.suppress(Exception):
            await parts.aclose()
        raise
    opened = NoraDoor(runner=runner, parts=parts, engine=engine)
    log.info("public api door listening on %s:%s", door.host, opened.port)
    return opened
