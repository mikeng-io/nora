"""Nora without her clocks: `nora work-door` waits for nothing and does one piece of recorded work
for each `POST /work`, through the look the loop that owns that work already has. It answers once
all it started has ended and every nudge has left, because its process may be frozen or stopped
the moment it answers. What stays owed is named in the answer and nudged for its time."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import nullcontext, suppress
from contextvars import copy_context
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal

from aiohttp import web

from nora.app.api import PRIVATE_API_PORT, open_private_door
from nora.app.lifecycle import close_dependencies
from nora.app.source_health import STEADY_READING_INTERVAL_MS
from nora.app.startup import StartupError
from nora.app.telegram_inside import TelegramInside
from nora.app.work_upkeep import Upkeep
from nora.domain.lineage import PORTAL, room_key
from nora.domain.usage import note_stop
from nora.domain.work_nudges import WorkKind, WorkNudges, send_nudge
from nora.infra.sql.engine import one_piece_of_work
from nora.infra.sql.work_nudges import nudges_of
from nora.obs.health import serve
from nora.people import OPERATOR_TOKEN_ENV
from nora.web.v1.services import Services

log = logging.getLogger("nora.app.work_door")

#: The kind that asks for everything, for the nudges that were lost.
SWEEP = "sweep"
LIVE_PATH, WORK_PATH = "/live", "/work"
HOST, PORT = "127.0.0.1", 9112
#: Work that falls due this soon is waited for in the call: a burst of messages still settling.
SETTLE_SECONDS = 5.0
#: Between two tries for work that is due but that another call is just taking.
_RETRY_SECONDS = 0.25
#: One try to bring back a platform that did not answer when this process started, and the rest
#: after it, so that a sweep over its rooms waits for it once.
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


class LookFailedError(Exception):
    """A look reported that part of it failed."""


class WorkDoor:
    def __init__(
        self, deps: Any, nudges: WorkNudges, *, reminding: bool,
        settle_seconds: float = SETTLE_SECONDS, upkeep: Callable[[], Awaitable[None]],
    ) -> None:
        self._deps, self._nudges, self._settle = deps, nudges, settle_seconds
        self._upkeep = upkeep
        self._rooms = deps.bridge_runtime.runner
        self._away_until: dict[str, float] = {}
        reminders, jobs = deps.proactive_poller, deps.job_results.poller
        self._kinds = {
            WorkKind.ROOM: _Kind(self._room, self._room_left),
            WorkKind.DUE_TIME: _Kind(self._due_time, deps.graph_observe.left),
            WorkKind.REFLECTION: _Kind(self._reflect, deps.wake_poller.left),
        }
        # What the settings leave off has no look here either: asked for, it is unavailable.
        if reminding:
            self._kinds[WorkKind.REMINDER] = _Kind(
                reminders.look, reminders.left)
        if jobs is not None:
            self._kinds[WorkKind.JOB_RESULT] = _Kind(self._job_results, jobs.left)
        if deps.otp is not None:
            self._kinds[WorkKind.SIGN_IN_CODE] = _Kind(
                lambda _: deps.otp.send_waiting(), deps.otp.left)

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

    async def sweep(self) -> Answer:
        """Ask once for everything recorded, whichever nudge was lost, then do the upkeep that is
        no one's work: the worst of the answers, or the soonest `later`."""
        rooms = self._deps.bridge_runtime.store.nonterminal_work
        units = sorted({room.unit for room in self._deps.config_reload.policy.rooms()
                        if room.unit})
        try:
            keys = {room_key(work.platform, work.conversation_id): None for work in await rooms()}
        except Exception as exc:  # noqa: BLE001 — unread rooms are unknown, never none
            log.warning("sweep unavailable (%s)", type(exc).__name__)
            return Answer("unavailable")
        of = {WorkKind.ROOM: keys, WorkKind.JOB_RESULT: ("",), WorkKind.SIGN_IN_CODE: ("",)}
        # Kinds in their declared order: a due time publishes the reminder that is looked for next.
        answers = [await self.work(kind, key) for kind in WorkKind if kind in self._kinds
                   for key in of.get(kind, units)]
        # A review that fails is paid for and leaves no trace but in memory, so nothing but the
        # sweep's own pace holds back its next try.
        for unit in units:
            self._deps.wake_poller.review(unit)
        await self._deps.wake_poller.drain()
        await self._upkeep()
        if any(answer.state == "unavailable" for answer in answers):
            return Answer("unavailable")
        at = min((answer.at for answer in answers if answer.at is not None), default=None)
        return Answer("done") if at is None else Answer("later", at)

    async def _due_time(self, unit: str) -> None:
        if not await self._deps.graph_observe.tick(unit):
            raise LookFailedError

    async def _reflect(self, unit: str) -> None:
        await self._deps.wake_poller.poll(unit, reviews=False)
        await self._deps.wake_poller.drain()

    async def _job_results(self, _job: str) -> None:
        await self._deps.job_results.recover()
        await self._deps.job_results.poller.tick()

    async def _room(self, key: str) -> None:
        """The room's arrivals in order, then at most one turn; soon-due work is waited for."""
        platform, _, conversation = key.partition(":")
        if platform != PORTAL and not await self._live(platform):
            raise PlatformAwayError(platform)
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

    async def _live(self, platform: str) -> bool:
        registry = self._deps.registry
        if (platform in registry and not registry.is_live(platform)
                and monotonic() >= self._away_until.get(platform, 0.0)):
            with suppress(TimeoutError):
                async with asyncio.timeout(_PLATFORM_SECONDS):
                    await registry.recover(platform)
            self._away_until[platform] = monotonic() + _PLATFORM_SECONDS
        return bool(registry.is_live(platform))


class WorkDoorProcess:
    """The door's listener and Nora's private one, by which a bridge hands her its events, both on
    this machine only. `run` serves until cancelled; `shutdown` stops the calls under way, which
    puts their work back, and then closes what Nora opened."""

    def __init__(
        self, cfg: Any, deps: Any, services: Services, *, unwrap: Unwrap, port: int,
        private_port: int = PRIVATE_API_PORT, telegram: TelegramInside,
    ) -> None:
        if cfg.settings.source == "database":
            raise StartupError(
                '[settings] source is "database": a change is carried out by a Nora that runs, '
                "and the work door starts none")
        rented = bool(cfg.computer.code_interpreter.arn)
        for name, on in (("subagent", cfg.subagent.enabled),
                         ("computer", cfg.computer.enabled and not rented)):
            if on:
                raise StartupError(
                    f"[{name}] enabled is true: its jobs live in the process that started them, "
                    "and the work door keeps none")
        #: The rented computer ends with the work it was rented for.
        self._computer = deps.computer.one_piece_of_work if deps.computer else nullcontext
        self.deps, self._unwrap, self._asked = deps, unwrap, port
        self._services, self._private_port = services, private_port
        self._telegram = telegram
        self._token = cfg.credentials.get(OPERATOR_TOKEN_ENV, "")
        self.private: web.AppRunner | None = None
        self._door = WorkDoor(
            deps, nudges_of(deps.bridge_runtime.store._engine), reminding=cfg.heartbeat.enabled,
            upkeep=Upkeep(cfg, deps).run)
        self._runner: web.AppRunner | None = None
        self._calls: set[asyncio.Task[Any]] = set()
        #: Where the calls are made: only there can they be told that the process stops.
        self._around = copy_context()
        self._read_at = 0.0

    @property
    def port(self) -> int:
        if self._runner is None:
            raise RuntimeError("the work door is not listening")
        return int(self._runner.addresses[0][1])

    async def start(self) -> None:
        self._around = copy_context()
        app = web.Application()
        app.router.add_get(LIVE_PATH, self._live)
        app.router.add_post(WORK_PATH, self._work)
        self.private = await open_private_door(
            self.deps, token=self._token, services=self._services, port=self._private_port)
        await self._telegram.listen(self.deps.bridge_runtime.store)
        self._runner = await serve(app, self._asked, host=HOST)
        log.info("work door listening on port %s", self.port)

    async def run(self) -> None:
        await self.start()
        await asyncio.Event().wait()

    async def shutdown(self) -> None:
        if self.deps.audit_log is not None:
            self.deps.audit_log.stopping()
        self._around.run(note_stop)
        for call in self._calls:
            call.cancel()
        await asyncio.gather(*self._calls, return_exceptions=True)
        await self.deps.wake_poller.stop()
        await close_dependencies(self.deps, health_runner=self._runner, api_runner=self.private)
        await self._telegram.close()

    async def _live(self, _request: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def _work(self, request: web.Request) -> web.Response:
        # A page in a browser on this machine cannot send this type here without being asked first.
        if request.content_type != "application/json":
            return web.json_response({"error": "send application/json"}, status=415)
        try:
            asked = self._unwrap(await request.json())
            if asked["kind"] == SWEEP:
                look = self._door.sweep()
            else:
                look = self._door.work(WorkKind(asked["kind"]), str(asked["key"]))
        except (LookupError, TypeError, ValueError):
            return web.json_response({"error": "send one kind and one key"}, status=400)
        call = asyncio.ensure_future(self._whole(look))
        self._calls.add(call)
        call.add_done_callback(self._calls.discard)
        answer = await call
        body = {"state": answer.state, **({"at": answer.at.isoformat()} if answer.at else {})}
        return web.json_response(body, status=503 if answer.state == "unavailable" else 200)

    async def _whole(self, look: Awaitable[Answer]) -> Answer:
        async with (one_piece_of_work(self.deps.bridge_runtime.store._engine),
                    self._telegram.one_piece_of_work()):
            async with self._computer():
                answer = await look
            await self._read_platforms()
            return answer

    async def _read_platforms(self) -> None:
        # No loop does it here, and the status page tells of a platform by this record alone.
        recorder = self.deps.health_recorder
        if recorder is None or monotonic() < self._read_at:
            return
        self._read_at = monotonic() + STEADY_READING_INTERVAL_MS / 1000
        await self._telegram.ask_again()
        for adapter in self.deps.registry:
            try:
                health = await adapter.health()
            except Exception as exc:  # noqa: BLE001 — a platform that cannot say never undoes the work
                log.warning("%s could not say how it is (%s)", adapter.platform, type(exc).__name__)
                await recorder.unknown(adapter.platform)
            else:
                await recorder.sample(health)
