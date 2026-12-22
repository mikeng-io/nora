"""The public API door as the running Nora serves it, when `[api.public]` `served_by` is "nora".

She hands in what she holds; the door's readers get a small engine of their own. Like the private
door, a door that cannot open leaves her running and says why once. Her health listener speaks for
her: this door serves no `/live` or `/ready`, since it is open exactly while she runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from nora.app.composition import wall_clock
from nora.app.public_door import (
    DoorParts,
    PublicDoorError,
    SharedParts,
    close_each,
    door_engine,
    door_settings,
    open_door_parts,
    public_door,
)
from nora.obs.health import serve

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.public_door_nora")

#: How long Nora's stop waits for the door's streams and requests to end.
CLOSE_SECONDS = 5.0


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
        """Close the streams with the listener, within `close_seconds`, then what was built for
        the door, then its engine; nothing Nora handed in."""
        # Each failure is logged by its class; Nora's own closing goes on.
        with contextlib.suppress(PublicDoorError):
            await close_each((self._stop_listening, self.parts.aclose, self.engine.dispose))
        log.info("public api door closed")

    async def _stop_listening(self) -> None:
        async with asyncio.timeout(self.close_seconds):
            await self.runner.cleanup()


async def open_public_door(cfg: Config, deps: Any, *, driven: bool) -> NoraDoor | None:
    """Open the public door inside this Nora when `served_by` is "nora". A setting that is
    missing, a part that cannot be built or a port that is taken leaves it closed: nobody's
    conversation depends on it. A driven or replayed Nora never opens it."""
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
    engine = door_engine(database_url, door)
    try:
        return await _serve(cfg, deps, engine, database_url)
    except Exception as exc:  # noqa: BLE001 — her conversations go on; the detail may name a host
        with contextlib.suppress(Exception):  # each close failure is logged by its class
            await engine.dispose()
        if isinstance(exc, OSError):
            log.error("public api door not opened on port %s: %s", door.port, exc.strerror)
        elif isinstance(exc, PublicDoorError):
            log.error("public api door not opened: %s", exc)
        else:
            log.error("public api door not opened: a part failed (%s)", type(exc).__name__)
        return None


async def _serve(cfg: Config, deps: Any, engine: AsyncEngine, database_url: str) -> NoraDoor:
    shared = SharedParts(
        managed=deps.managed_services, doctrine=deps.doctrine_store, blobs=deps.blobs,
        metrics=deps.metrics, session=deps.managed_session, codes=deps.otp, records=deps.audit,
    )
    parts = await open_door_parts(cfg, engine, policy=deps.config_reload.policy,
                                  database_url=database_url, shared=shared)
    door = cfg.api.public
    try:
        try:
            # Her work runner runs the portal's turns: a message sent here is answered.
            app = public_door(parts, portal_answered=deps.bridge_runtime is not None)
        except ValueError as exc:
            raise PublicDoorError(f"[api.public] portal_origin: {exc}") from None
        runner = await serve(app, door.port, host=door.host)
    except BaseException:
        with contextlib.suppress(Exception):
            await parts.aclose()
        raise
    opened = NoraDoor(runner=runner, parts=parts, engine=engine)
    log.info("public api door listening on %s:%s", door.host, opened.port)
    return opened
