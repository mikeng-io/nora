"""Controllers to test against: one in this process that a test can look into, and the real one of
`deploy/voice-sidecar` as a process of its own, over stand-ins for Discord. Both serve the `voice`
contract, and one suite holds them to the same rules."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import create_autospec

import aiohttp
import discord
import pytest
from aiohttp import web

from nora.domain.api import ContractName, OperationOutcome, OperationRequest, ServiceRegistration
from nora.domain.operation_records import Ended
from nora.domain.ports import ResolvedTrack
from nora.infra.operation_records import FileOperationRecords
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.platform.bridge.serving import NORA, Beside
from nora.platform.discord.music_commands import people_in_voice, resume_persisted_sessions
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.music_tool_bridge import DiscordMusicToolBridge
from nora.subject.platform_bridge import StandInBridge
from nora.testing.music import FakeMusicQueueStore, FakeMusicSessionStore
from nora.voice.adapters.contract import (
    CONNECTION_KINDS,
    CONTROLLER,
    PLAYER_CALLS,
    SoundingItem,
    VoiceConnectionItem,
    connection_operations,
    connections_route,
)
from nora.voice.adapters.player import VoicePlayer, player_part
from nora.web.v1 import RoomRef, build_part, measured_health_route
from nora.web.v1.services import Services, issue_service_credential
from tests.unit.test_music_player_manager import _StubSource

SIDECAR = Path(__file__).resolve().parents[1] / "deploy" / "voice-sidecar"
GUILD, ROOM = "111111111111111111", "222222222222222222"
OWNER_CREDENTIAL, _RECOGNISER = issue_service_credential()
_OWNER = ServiceRegistration(
    name="nora", contracts=frozenset({ContractName.VOICE, ContractName.SYSTEM}),
    kinds=frozenset(f"voice.{kind}" for kind in CONNECTION_KINDS))
_numbers = itertools.count(1)
#: Nora herself and the controller, as the process with the player knows them.
NORA_CREDENTIAL, _NORA_RECOGNISER = issue_service_credential()
CONTROLLER_CREDENTIAL, _CONTROLLER_RECOGNISER = issue_service_credential()
TEXT_ROOM, ASKER = f"{GUILD}/555555555555555555", "666666666666666666"
SONGS = {name: ResolvedTrack(
    title=f"Song {name}", stream_url=f"https://cdn.example/{name}", duration_seconds=200,
    source="youtube", source_id=name, locator=f"locator-{name}") for name in ("a", "b", "c")}


class FakeVoiceController:
    """One server's controller. It keeps what it was asked for, in the order it did it; a test may
    make it hold an operation, lose the answers to some, or start anew."""

    def __init__(self, guild_id: str = GUILD) -> None:
        self.guild_id = guild_id
        self.done: list[OperationRequest] = []
        self.asked: list[str] = []
        self.room: str | None = None
        self.playback: str | None = None
        self.paused = False
        self.speaking = self.events = 0
        self.volume: int | None = None
        #: How far its sound is: it moves on whenever somebody looks.
        self._position = 0.0
        #: While it is set and not open, an operation waits before it is done.
        self.gate: asyncio.Event | None = None
        #: How many answers to operations are lost after the operation was done.
        self.loses = 0
        self.join_fails = False
        self._begin_anew()

    def _begin_anew(self) -> None:
        # A process of its own: what it knew of operations and its sounds end with it.
        self._kept = tempfile.TemporaryDirectory(prefix="fake-controller-")
        self._records = FileOperationRecords(
            Path(self._kept.name) / "operations", source="fake", keep=timedelta(hours=1))
        self.run, self.playback, self.paused, self.speaking = self._new_run(), None, False, 0

    def _new_run(self) -> str:
        self.since = datetime.now(UTC)
        return f"run-{next(_numbers)}"

    def restart(self, *, connected: bool | None = None) -> None:
        """It started again, and is in the room it was in unless told otherwise."""
        if connected is False:
            self.room = None
        self._begin_anew()

    def move(self, room: str) -> None:
        """Somebody moved her: the same connection with its sound, and a run of its own."""
        since = self.since
        self.room, self.run, self.speaking = room, self._new_run(), 0
        self.since = since

    def finish_speech(self) -> None:
        self.speaking = 0

    def did(self, kind: str) -> list[Any]:
        """The operations of a kind it did."""
        return [one.payload for one in self.done if one.payload.kind == kind]

    async def _effect(self, request: OperationRequest) -> Ended:
        asked = request.payload
        if asked.subject != self.guild_id:
            return Ended(OperationOutcome.REJECTED, "no_such_connection")
        if asked.run != self.run:
            return Ended(OperationOutcome.UNCERTAIN, "earlier_run")
        if self.gate is not None:
            await self.gate.wait()
        ended = self._do(asked)
        if ended.outcome is OperationOutcome.COMPLETE:
            self.done.append(request)
        return ended

    def _do(self, asked: Any) -> Ended:
        kind, done = asked.kind, Ended(OperationOutcome.COMPLETE)
        if kind == "join":
            return self._join(asked.room)
        if self.room is None:
            return Ended(OperationOutcome.REJECTED, "not_connected")
        if kind in ("pause", "resume"):
            if self.speaking:
                return Ended(OperationOutcome.REJECTED, "pause_during_speech")
            if self.playback is None:
                return Ended(OperationOutcome.REJECTED, "nothing_playing")
            self.paused = kind == "pause"
        elif kind == "say":
            self.speaking += 1
        elif kind == "set_volume":
            self.volume = asked.percent
        elif kind == "play":
            self.playback, self.paused = f"playback-{next(_numbers)}", False
            return Ended(OperationOutcome.COMPLETE, said={"playback": self.playback})
        else:  # stop and leave
            self.playback, self.paused = None, False
            if kind == "leave":
                self.room, self.run, self.speaking = None, self._new_run(), 0
        return done

    def _join(self, room: str) -> Ended:
        if self.join_fails:
            return Ended(OperationOutcome.REJECTED, "join_failed")
        if self.room not in (None, room):
            return Ended(OperationOutcome.REJECTED, "connected_elsewhere")
        if self.room is None:
            self.room, self.run = room, self._new_run()
        return Ended(OperationOutcome.COMPLETE, said={"run": self.run})

    async def _connections(self) -> list[VoiceConnectionItem]:
        self._position += 0 if self.paused else 1
        sounding = None if self.playback is None else SoundingItem(
            playback=self.playback, position_seconds=self._position, unheard=False, takers=1,
            state="suspended" if self.speaking else "paused" if self.paused else "playing")
        return [VoiceConnectionItem(
            id=self.guild_id, run=self.run, since=self.since, sounding=sounding,
            state="idle" if self.room is None else "connected",
            room=None if self.room is None else RoomRef(id=self.room, name=None),
            speaking=self.speaking, events=self.events)]

    def app(self) -> web.Application:
        async def _measure() -> tuple[datetime, tuple[()]]:
            return datetime.now(UTC), ()

        class _Records:
            """Those there are now, as a new start leaves none."""

            async def submit(_self, request: OperationRequest, *, effect: Any) -> Any:  # noqa: N805
                self.asked.append(str(request.payload.id))
                return await self._records.submit(request, effect=effect)

            async def get(_self, request: Any) -> Any:  # noqa: N805
                return await self._records.get(request)

        @web.middleware
        async def _lossy(request: web.Request, handler: Any) -> web.StreamResponse:
            answer = await handler(request)
            if request.method == "POST" and self.loses > 0:
                self.loses -= 1
                if request.transport is not None:
                    request.transport.abort()
            return answer

        app = build_part(
            services=Services([(_OWNER, _RECOGNISER)]),
            health=measured_health_route(_measure, source="fake"),
            routes=(connections_route(self._connections, source="fake"),),
            operations=(connection_operations(_Records(), self._effect),),
            record=lambda *_: None, trace_id=lambda: None)
        app.middlewares.insert(0, _lossy)
        return app


async def until(true: Callable[[], Any], seconds: float = 20.0) -> None:
    """Wait for what another process or task does, which tells nobody."""
    async with asyncio.timeout(seconds):
        while not true():  # noqa: ASYNC110 — see above
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def served(app: web.Application) -> AsyncIterator[str]:
    """Serve it as a process does, where a caller that goes away ends nothing: aiohttp's own test
    server would cancel the handler with it."""
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    finally:
        await runner.cleanup()


@dataclass
class NodeController:
    """The real controller, and what its stand-ins let a test do to it."""

    address: str
    control: str
    server: str
    room: str
    credential: str
    other: str
    narrow: str

    async def ask(self, path: str) -> Any:
        async with aiohttp.ClientSession() as session, session.post(self.control + path) as said:
            said.raise_for_status()
            return await said.json()


@contextlib.asynccontextmanager
async def node_controller(*args: str) -> AsyncIterator[NodeController]:
    """Its process, for as long as a test wants it."""
    if (node := shutil.which("node")) is None:
        pytest.skip("node is not installed")
    process = await asyncio.create_subprocess_exec(
        node, str(SIDECAR / "test" / "stand_in.mjs"), *args, stdout=asyncio.subprocess.PIPE)
    try:
        if process.stdout is None:
            raise RuntimeError("the controller has no output")
        line = await asyncio.wait_for(process.stdout.readline(), 20)
        yield NodeController(**json.loads(line))
    finally:
        process.kill()
        await process.wait()


class PlayerWorld:
    """The process that owns the connections, its player over the real hub and manager and the
    in-process controller, served as a process serves it. `start` is also what starts it again,
    over what it keeps."""

    def __init__(self, kept: Path, controller_url: str) -> None:
        self.rooms = {TEXT_ROOM}
        self.admitted = {ASKER}
        self.source = _StubSource(dict(SONGS))
        self.stores = FakeMusicQueueStore(), FakeMusicSessionStore()
        #: Who sits in the one voice room Discord knows; `gateway` is whether Discord's own
        #: connection is there.
        self.people, self.gateway = [SimpleNamespace(bot=False)], True
        self.voice_room = ROOM
        self._kept, self._controller = kept, controller_url
        self.address, self._stop = "", contextlib.AsyncExitStack()

    async def start(self, *, ready: bool = True) -> None:
        """Start it, up to where Discord is there and it has taken up what there was."""
        await self.stop()
        self.hub = VoiceControllerHub({GUILD: VoiceControllerClient(
            self._controller, OWNER_CREDENTIAL, attempt_seconds=5.0, request_seconds=5.0)})
        queue, sessions = self.stores
        self.manager = MusicPlayerManager(
            queue_store=queue, session_store=sessions, track_source=self.source,
            idle_timeout_seconds=300.0, spawn=asyncio.ensure_future, clock_sleep=_never,
            playback_probe=self.hub.expected_playback_id, generation_probe=self.hub.generation_for,
            drop_voice_session=self.hub.drop, exit_voice_session=self.hub.exit,
            read_playback=self.hub.read_playback, room_probe=self.hub.channel_for)
        self.tool = tool = _InTheVoiceRoom(
            adapter=SimpleNamespace(current_client=self._client), manager=self.manager,
            hub=self.hub, voice_guild_ids=frozenset({GUILD}))
        player = VoicePlayer(
            tool=tool, manager=self.manager, hub=self.hub, rooms=lambda: self.rooms,
            admits=lambda _room, accounts: bool(self.admitted & set(accounts)))
        routes, operations = player_part(
            player, records=self._kept / "voice-operations", source="player")
        self.bridge = StandInBridge("discord", beside=Beside(routes, operations))
        self.address = await self._stop.enter_async_context(served(self.bridge.part(Services([
            (replace(NORA, contracts=NORA.contracts | {ContractName.VOICE},
                     kinds=NORA.kinds | PLAYER_CALLS), _NORA_RECOGNISER),
            (CONTROLLER, _CONTROLLER_RECOGNISER)]))))
        if ready:
            await self.ready()

    async def ready(self) -> None:
        """What the bridge does when Discord is there (`DiscordBridgeApp.on_gateway_ready`)."""
        await resume_persisted_sessions(self._client(), self.manager, hub=self.hub)
        self.manager.start_liveness_watch(people_in_voice(self._client))
        await self.hub.adopt_boot_voice_sessions([GUILD])

    def _client(self) -> Any:
        if not self.gateway:
            return None
        room = create_autospec(discord.VoiceChannel, instance=True, id=int(self.voice_room))
        room.members = self.people
        return SimpleNamespace(
            get_channel=lambda channel_id: room if channel_id == room.id else None)

    async def stop(self) -> None:
        await self._stop.aclose()
        self._stop = contextlib.AsyncExitStack()

    async def report(self, event: str, *, id: str | None = None, server: str = GUILD,
                     credential: str = CONTROLLER_CREDENTIAL, **said: Any) -> dict[str, Any]:
        """What a controller sends when something happened on a connection."""
        body = {"id": id or f"event-{next(_numbers)}", "kind": "playback_event", "subject": server,
                "event": event, "number": 1,
                "generation": self.hub.generation_for(GUILD) or "none", **said}
        return await self.ask(body, credential)

    async def ask(
        self, body: dict[str, Any] | None = None, credential: str = CONTROLLER_CREDENTIAL,
        path: str = "/v1/voice/operations",
    ) -> dict[str, Any]:
        async with aiohttp.ClientSession(headers={
                "Authorization": f"Bearer {credential}"}) as session, session.request(
                    "GET" if body is None else "POST", self.address + path, json=body) as answer:
            return {"status": answer.status, **await answer.json()}


async def _never(_seconds: float) -> None:
    await asyncio.Event().wait()


class _InTheVoiceRoom(DiscordMusicToolBridge):
    """The player's own tool, with whoever asks sitting in the voice room."""

    asker_in = ROOM

    def _member_voice_channel(self, conversation_id: str, sender_ids: frozenset[str]) -> Any:
        return SimpleNamespace(id=int(self.asker_in))


@contextlib.asynccontextmanager
async def player_world(kept: Path) -> AsyncIterator[tuple[FakeVoiceController, PlayerWorld]]:
    controller = FakeVoiceController()
    async with served(controller.app()) as address:
        world = PlayerWorld(kept, address)
        try:
            await world.start()
            yield controller, world
        finally:
            await world.stop()
