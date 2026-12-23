"""Nora without her clocks: `nora work-door` waits for nothing and does one piece of recorded work
for each `POST /work`, through the look the loop that owns that work already has. It answers once
all it started has ended and every nudge has left, because its process may be frozen or stopped
the moment it answers. What stays owed is named in the answer and nudged for its time."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal

from aiohttp import web

from nora.app.api import PRIVATE_API_PORT, open_private_door
from nora.app.lifecycle import close_dependencies
from nora.app.startup import StartupError
from nora.domain.lineage import PORTAL
from nora.domain.work_nudges import WorkKind, WorkNudges, send_nudge
from nora.infra.sql.work_nudges import nudges_of
from nora.obs.health import serve
from nora.people import OPERATOR_TOKEN_ENV
from nora.web.v1.services import Services

log = logging.getLogger("nora.app.work_door")

LIVE_PATH, WORK_PATH = "/live", "/work"
HOST, PORT = "127.0.0.1", 9112
#: Work that falls due this soon is waited for in the call: a burst of messages still settling.
SETTLE_SECONDS = 5.0
#: Between two tries for work that is due but that another call is just taking.
_RETRY_SECONDS = 0.25
#: One try to bring back a platform that did not answer when this process started.
_PLATFORM_SECONDS = 10.0

State = Literal["done", "later", "unavailable"]
Unwrap = Callable[[Any], Any]


@dataclass(frozen=True)
class Answer:
    """`later` names when the rest can be taken; `unavailable` means it is not known."""

    state: State
    at: datetime | None = None


@dataclass(frozen=True)
class _Kind:
    """One kind of work: its loop's single look, and when what is left under a key is due."""

    look: Callable[[str], Awaitable[object]]
    left: Callable[[str], Awaitable[datetime | None]]


class PlatformAwayError(Exception):
    """The room's platform is off or does not answer, so its work cannot be taken here."""


class WorkDoor:
    def __init__(
        self, deps: Any, nudges: WorkNudges, *, settle_seconds: float = SETTLE_SECONDS,
    ) -> None:
        self._deps, self._nudges, self._settle = deps, nudges, settle_seconds
        self._rooms = deps.bridge_runtime.runner
        self._kinds = {WorkKind.ROOM: _Kind(self._room, self._room_left)}

    async def work(self, kind: WorkKind, key: str) -> Answer:
        """Do one piece of `kind` under `key`."""
        try:
            asked = self._kinds[kind]
            try:
                await self._deps.config_reload.apoll()
                await asked.look(key)
            finally:
                await self._deps.background.drain()
            at = await asked.left(key)
        except Exception as exc:  # noqa: BLE001 — whatever failed, the work is recorded and not known to be done
            log.warning("%s work unavailable (%s)", kind.value, type(exc).__name__)
            return Answer("unavailable")
        if at is None:
            return Answer("done")
        send_nudge(self._nudges, kind, key, at)
        return Answer("later", at)

    async def _room(self, key: str) -> None:
        """The room's arrivals in order, then at most one turn; soon-due work is waited for."""
        platform, _, conversation = key.partition(":")
        await self._ready(platform)
        until = monotonic() + self._settle
        while True:
            kind = await self._rooms.look(platform, conversation)
            if kind == "turn":
                return
            if kind is not None:
                continue
            due = await self._room_left(key)
            if due is None:
                return
            wait = max(_RETRY_SECONDS, (due - datetime.now(UTC)).total_seconds())
            if monotonic() + wait > until:
                return
            await asyncio.sleep(wait)

    async def _room_left(self, key: str) -> datetime | None:
        platform, _, conversation = key.partition(":")
        due: datetime | None = await self._deps.bridge_runtime.store.next_due(
            platform, conversation)
        return due

    async def _ready(self, platform: str) -> None:
        registry = self._deps.registry
        if platform == PORTAL or registry.is_live(platform):
            return
        if registry.state_of(platform) == "degraded":
            async with asyncio.timeout(_PLATFORM_SECONDS):
                await registry.recover(platform)
            return
        raise PlatformAwayError(platform)


class WorkDoorProcess:
    """The door's listener and Nora's private one, by which a bridge hands her its events, both on
    this machine only. `run` serves until cancelled; `shutdown` stops the calls under way, which
    puts their work back, and then closes what Nora opened."""

    def __init__(
        self, cfg: Any, deps: Any, services: Services, *, unwrap: Unwrap, port: int,
        private_port: int = PRIVATE_API_PORT,
    ) -> None:
        for name in ("subagent", "computer"):
            if getattr(cfg, name).enabled:
                raise StartupError(
                    f"[{name}] enabled is true: its jobs live in the process that started them, "
                    "and the work door keeps none")
        self.deps, self._unwrap, self._asked = deps, unwrap, port
        self._services, self._private_port = services, private_port
        self._token = cfg.credentials.get(OPERATOR_TOKEN_ENV, "")
        self.private: web.AppRunner | None = None
        self._door = WorkDoor(deps, nudges_of(deps.bridge_runtime.store._engine))
        self._runner: web.AppRunner | None = None
        self._calls: set[asyncio.Task[Any]] = set()

    @property
    def port(self) -> int:
        if self._runner is None:
            raise RuntimeError("the work door is not listening")
        return int(self._runner.addresses[0][1])

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get(LIVE_PATH, self._live)
        app.router.add_post(WORK_PATH, self._work)
        self.private = await open_private_door(
            self.deps, token=self._token, services=self._services, port=self._private_port)
        self._runner = await serve(app, self._asked, host=HOST)
        log.info("work door listening on port %s", self.port)

    async def run(self) -> None:
        await self.start()
        await asyncio.Event().wait()

    async def shutdown(self) -> None:
        for call in self._calls:
            call.cancel()
        await asyncio.gather(*self._calls, return_exceptions=True)
        await close_dependencies(self.deps, health_runner=self._runner, api_runner=self.private)

    async def _live(self, _request: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def _work(self, request: web.Request) -> web.Response:
        # A page in a browser on this machine cannot send this type here without being asked first.
        if request.content_type != "application/json":
            return web.json_response({"error": "send application/json"}, status=415)
        try:
            asked = self._unwrap(await request.json())
            kind, key = WorkKind(asked["kind"]), str(asked["key"])
        except (LookupError, TypeError, ValueError):
            return web.json_response({"error": "send one kind and one key"}, status=400)
        call = asyncio.ensure_future(self._door.work(kind, key))
        self._calls.add(call)
        call.add_done_callback(self._calls.discard)
        answer = await call
        body = {"state": answer.state, **({"at": answer.at.isoformat()} if answer.at else {})}
        return web.json_response(body, status=503 if answer.state == "unavailable" else 200)
