"""The Signal, Telegram and Discord bridges whole, over a real Postgres and a platform of ours: what
a test needs to start one, end it in the middle of an effect and start it again."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import discord
import sqlalchemy as sa
from aiohttp import web

from nora.domain.api import ContractName, OperationOutcome, OperationRequest
from nora.domain.operation_records import Ended
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.music_queue import SqlMusicQueueStore
from nora.infra.sql.music_session import SqlMusicSessionStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.obs.metrics import Metrics
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.operations import BridgeActionRecords
from nora.platform.bridge.service import DurableActionService
from nora.platform.bridge.serving import NORA, PROJECTION, Beside, end_serving
from nora.platform.discord.bridge_app import ACTIONS, DiscordBridge, DiscordRestActionService
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.testing.signal_daemon import FakeSignalDaemon
from nora.testing.telegram_bot_api import FakeBotApi
from nora.voice import CONTROLLER, PLAYER_CALLS, VoicePlayer, player_part
from nora.web.v1.services import Services, issue_service_credential
from tests.fakes import (
    FakeDiscordChannel,
    FakeDiscordClient,
    FakeDiscordGuild,
    FakeDiscordMember,
)
from tests.unit.test_music_player_manager import _StubSource
from tests.voice_worlds import OWNER_CREDENTIAL, SONGS, FakeVoiceController, served

GOOD, _GOOD = issue_service_credential()
OTHER, _OTHER = issue_service_credential()
NARROW, _NARROW = issue_service_credential()
FOREIGN, _FOREIGN = issue_service_credential()
#: Whatever any bridge's document describes, what a voice controller reports among it.
_ALL = replace(NORA, contracts=NORA.contracts | {ContractName.VOICE},
               kinds=NORA.kinds | PLAYER_CALLS | CONTROLLER.kinds)
SERVICES = {platform: Services([
    (nora, _GOOD), (replace(nora, name="another"), _OTHER), (PROJECTION, _NARROW)])
    for platform, nora in (("signal", NORA), ("telegram", NORA), ("discord", _ALL))}
ACCOUNT = "acct-1"
_BOT_TOKEN = "7000000001:GENERATEDfakeTokenValue_0123456789abc"  # noqa: S105 — generated

GROUP, SENDER, OWN = "g-room-1", "+00000000002", "+00000000001"
CHAT = "-1009000000001"
GUILD, CHANNEL, VOICE = "100000000000000001", "100000000000000002", "100000000000000003"
MEMBERS = ("100000000000000004", "100000000000000005")
#: By platform, a room and the server it is on.
ROOMS = {"signal": GROUP, "telegram": CHAT, "discord": f"{GUILD}/{CHANNEL}"}


def signal_wrapper() -> Any:
    """The Signal bridge's own module, which stands beside its image."""
    name = "signal_bridge_wrapper"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[1] / "deploy/signal-bridge/wrapper.py"
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


class Outside:
    """A platform's servers: every effect happens and is counted, and then its answer may be broken
    off, or not come before the bridge has ended."""

    def __init__(self) -> None:
        self.effects, self.breaks_next, self.loses_next = 0, False, False
        self.ended = asyncio.Event()
        self._put_and_lost: set[str] = set()

    async def happened(self) -> bool:
        """One effect was had; False when the connection breaks now."""
        self.effects += 1
        if self.breaks_next:
            self.breaks_next = False
            return False
        if self.loses_next:
            self.loses_next = False
            await self.ended.wait()
        return True

    def over(
        self, app: web.Application, is_effect: Callable[[web.Request], Awaitable[bool]],
    ) -> web.Application:
        """`app` with this happening to its effects. An HTTP client repeats a `PUT` whose connection
        broke, because what is there already is put there again without any effect."""
        @web.middleware
        async def _outside(request: web.Request, handler: Any) -> web.StreamResponse:
            answer = await handler(request)
            if request.path in self._put_and_lost:
                self._put_and_lost.discard(request.path)
            elif await is_effect(request) and not await self.happened():
                if request.method == "PUT":
                    self._put_and_lost.add(request.path)
                assert request.transport is not None
                request.transport.abort()
                raise ConnectionResetError("broken off")
            return answer

        app.middlewares.insert(0, _outside)
        return app


class World:
    """One bridge over its platform. `start` is also what starts it again."""

    platform = ""
    #: How long aiohttp waits for a call when the bridge ends; its own process leaves it at 60.
    shutdown_seconds = 0.05

    def __init__(self, database_url: str, kept: Path) -> None:
        self.engine = create_sql_engine(database_url)
        self.database_url, self.kept, self.outside = database_url, kept, Outside()
        self.bridge: Any = None
        self.records: Any = None
        self.line = ""
        self._servers: list[web.AppRunner] = []
        self._running: list[asyncio.Task[Any]] = []

    async def serve(self, app: web.Application, port: int = 0, *, seconds: float = 0.05) -> str:
        """As a bridge's own process serves it: a client that hangs up ends nothing there, which
        aiohttp's `TestServer` does."""
        server = web.AppRunner(app, access_log=None, shutdown_timeout=seconds)
        await server.setup()
        await web.TCPSite(server, "127.0.0.1", port, reuse_address=True).start()
        self._servers.append(server)
        return "http://{}:{}".format(*server.addresses[0])

    async def pending_line(self, room: str | None = None) -> str:
        """A line Nora wrote down before it is sent."""
        async with self.engine.begin() as conn:
            return str((await conn.execute(sa.insert(MESSAGES).values(
                platform=self.platform, conversation_id=room or ROOMS[self.platform],
                conversation_type="group", sender_id="nora", ts=1, body="pending", is_nora=1,
                delivery_status="pending", raw_json=json.dumps({"tag_id": uuid4().hex}))
                .returning(MESSAGES.c.id))).scalar_one())

    async def open_platform(self) -> None:
        raise NotImplementedError

    async def open_bridge(self) -> web.Application:
        raise NotImplementedError

    async def __aenter__(self) -> World:
        self.line = await self.pending_line()
        await self.open_platform()
        return self

    async def start(self, port: int = 0) -> str:
        """End the process there is, in the middle of whatever it does, and start one anew."""
        await self.end()
        return await self.serve(await self.open_bridge(), port, seconds=self.shutdown_seconds)

    async def end(self) -> None:
        """As at a release: nobody listens at the bridge's address any more."""
        await self._end_bridge()

    async def ask_to_stop(self) -> None:
        """What each bridge's own process does first when it is asked to end; then it is gone."""
        serving = self._servers.pop()
        await end_serving(serving, self.records)
        if serving.server is not None:
            await serving.server.shutdown(0.05)

    async def _end_bridge(self) -> None:
        for task in self._running:
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
        self._running.clear()
        while len(self._servers) > 1:
            await self._servers.pop().cleanup()
        self.outside.ended.set()
        self.outside.ended = asyncio.Event()

    async def __aexit__(self, *_exc: object) -> None:
        await self._end_bridge()
        for server in self._servers:
            await server.cleanup()
        await self.engine.dispose()


class SignalWorld(World):
    platform = "signal"

    async def open_platform(self, port: int = 0) -> None:
        daemon = FakeSignalDaemon()
        daemon.groups = [{"id": GROUP, "name": "Sample", "members": [
            {"number": SENDER, "uuid": str(uuid4())}, {"number": OWN}]}]
        self.daemon = daemon

        async def _is_effect(request: web.Request) -> bool:
            return request.method == "POST" and str(
                (await request.json()).get("method")).startswith("send")

        self.platform_url = await self.serve(self.outside.over(daemon.app(), _is_effect), port)

    async def open_bridge(self) -> web.Application:
        wrapper = signal_wrapper()
        self.bridge = wrapper.Bridge(wrapper.BridgeConfig(
            account_key=ACCOUNT, services=SERVICES[self.platform], signal_http=self.platform_url,
            signal_account=OWN, port=0, redis_url="", database_url=self.database_url,
            journal_path=self.kept / "journal.jsonl", attach_dir=self.kept / "attachments",
            projection_dir=self.kept, correlation_key=b"made-up-key", key_version=1,
            intake=IntakeSettings("http://127.0.0.1:1", "made-up")),
            store=SqlBridgeStore(self.engine), metrics=Metrics())
        self.records = self.bridge.records
        app: web.Application = self.bridge.routes()
        return app


class TelegramWorld(World):
    platform = "telegram"

    async def open_platform(self) -> None:
        self.api = FakeBotApi(token=_BOT_TOKEN)
        self.api.add_chat({"id": int(CHAT), "type": "supergroup", "title": "Sample"})

        async def _is_effect(request: web.Request) -> bool:
            return request.path.endswith("/sendMessage")

        self.platform_url = await self.serve(self.outside.over(self.api.app(), _is_effect))

    async def open_bridge(self) -> web.Application:
        self.bridge = TelegramBridge(
            TelegramBridgeConfig(
                account_key=ACCOUNT, services=SERVICES[self.platform], bot_token=_BOT_TOKEN,
                api_base=self.platform_url, port=0, redis_url="", database_url=self.database_url,
                journal_path=self.kept / "journal.jsonl", projection_dir=self.kept,
                correlation_key=b"made-up-key", key_version=1,
                intake=IntakeSettings("http://127.0.0.1:1", "made-up")),
            api=BotApi(_BOT_TOKEN, base_url=self.platform_url), redis_client=None,
            store=SqlBridgeStore(self.engine), metrics=Metrics())
        assert await self.bridge.identify()
        self.records = self.bridge.records
        app: web.Application = self.bridge.routes()
        return app

    async def _end_bridge(self) -> None:
        if self.bridge is not None:
            await self.bridge.api.close()
        await super()._end_bridge()


class _Counted(VoicePlayer):
    """The player, each thing it does counted as an effect, after whatever was being said."""

    world: DiscordWorld

    async def effect(self, request: OperationRequest) -> Ended:
        self.world.controller.finish_speech()
        ended = await super().effect(request)
        if ended.outcome is OperationOutcome.COMPLETE and not await self.world.outside.happened():
            raise ConnectionResetError("broken off")
        return ended


class DiscordWorld(World):
    platform = "discord"

    async def open_platform(self) -> None:
        self.posts: list[str] = []
        self.controller = FakeVoiceController(GUILD)
        self._voice = contextlib.AsyncExitStack()
        # The one call to Discord a gateway of ours cannot answer.
        self._voice.enter_context(patch.object(discord.app_commands.CommandTree, "sync"))
        self._controller_url = await self._voice.enter_async_context(
            served(self.controller.app()))

        async def _post(request: web.Request) -> web.Response:
            await request.read()
            self.posts.append(request.match_info["channel"])
            return web.json_response({"id": str(777000110 + len(self.posts))})

        async def _react(_request: web.Request) -> web.Response:
            return web.Response(status=204)

        app = web.Application()
        app.router.add_post("/channels/{channel}/messages", _post)
        app.router.add_route(
            "*", "/channels/{channel}/messages/{message}/reactions/{emoji}/@me", _react)

        async def _is_effect(_request: web.Request) -> bool:
            return True

        self.platform_url = await self.serve(self.outside.over(app, _is_effect))

    async def _touched(self, *_args: Any, **_kwargs: Any) -> None:
        """What the gateway's own client does, which no server of ours sees."""
        if not await self.outside.happened():
            raise ConnectionResetError("broken off")

    async def open_bridge(self) -> web.Application:
        self.guild = guild = FakeDiscordGuild(int(GUILD))
        guild.name = "Sample"  # type: ignore[attr-defined]
        text = FakeDiscordChannel(int(CHANNEL), "general", guild, 0)
        voice = FakeDiscordChannel(int(VOICE), "voice", guild, 2)
        guild.channels.extend([text, voice])
        text.typing = self._touched
        text.fetch_message.return_value = SimpleNamespace(id=777000111, edit=self._touched)
        for member in MEMBERS:
            voice.members.append(guild.add_member(
                FakeDiscordMember(int(member), voice=SimpleNamespace(channel=voice))))
        hub = VoiceControllerHub({GUILD: VoiceControllerClient(
            self._controller_url, OWNER_CREDENTIAL)})
        manager = MusicPlayerManager(
            queue_store=SqlMusicQueueStore(self.engine),
            session_store=SqlMusicSessionStore(self.engine),
            track_source=_StubSource({"a song": SONGS["a"]}),
            idle_timeout_seconds=300.0, spawn=asyncio.ensure_future,
            playback_probe=hub.expected_playback_id, generation_probe=hub.generation_for,
            drop_voice_session=hub.drop, exit_voice_session=hub.exit,
            room_probe=hub.channel_for)
        self.bridge = bridge = DiscordBridge(
            services=SERVICES[self.platform], account_key=ACCOUNT, manager=manager, hub=hub,
            voice_guild_ids=frozenset({GUILD}),
            client=FakeDiscordClient([guild]), bot_token=_BOT_TOKEN, api_base=self.platform_url,
            correlation_key=b"made-up-key", custody_dir=self.kept / "attachments",
            journal=Journal(self.kept / "journal.jsonl"),
            projection=lambda: {"enabled": True, "rooms": [ROOMS["discord"]],
                                "room_receipt_senders": {ROOMS["discord"]: ["*"]}},
            metrics=Metrics())
        player = _Counted(tool=bridge.tool, manager=manager, hub=hub, rooms=bridge.admitted_rooms,
                          admits=bridge.admit_requester)
        player.world = self
        self.records = BridgeActionRecords(DurableActionService(
            store=SqlBridgeStore(self.engine), platform="discord", account_key=ACCOUNT,
            execute=DiscordRestActionService(bridge).run, receipt_intents=frozenset, ops=ACTIONS),
            source="discord-bridge")
        bridge.attach(records=self.records, beside=Beside(*player_part(
            player, records=self.kept / "voice-operations.sqlite", source="discord-bridge")))
        app = bridge.routes()
        self._running.append(asyncio.create_task(bridge.start()))
        async with asyncio.timeout(10):
            # Until it has taken up its connections it takes no event of a controller, on purpose.
            while not (bridge.self_id and hub.adopted) or (  # noqa: ASYNC110 — it tells nobody
                    self.controller.room is not None and not manager.has_session(GUILD)):
                await asyncio.sleep(0.01)
        if self.controller.room is None:  # once: a later start takes up what there is
            for _ in range(40):
                await manager.play(
                    guild_id=GUILD, query_or_url="a song", requested_by=MEMBERS[0],
                    added_at=datetime.now(UTC), connect=lambda: hub.join(GUILD, VOICE),
                    voice_channel_id=VOICE, notify_channel_id=CHANNEL)
        return app

    async def _end_bridge(self) -> None:
        await super()._end_bridge()
        if self.bridge is not None:
            with contextlib.suppress(Exception):
                await self.bridge.close()

    async def __aexit__(self, *_exc: object) -> None:
        await super().__aexit__(*_exc)
        await self._voice.aclose()


WORLDS: dict[str, type[World]] = {
    world.platform: world for world in (SignalWorld, TelegramWorld, DiscordWorld)}


def act(kind: str, platform: str, line: str, **said: Any) -> dict[str, Any]:
    """An operation of `kind` in the platform's room, for the line Nora wrote down."""
    room = ROOMS[platform]
    of_message = {"room": room, "subject": "777000111", "account": SENDER,
                  "sent_at": datetime(2026, 12, 25, tzinfo=UTC).isoformat()}
    bodies: dict[str, dict[str, Any]] = {
        "send": {"subject": room, "text": "hello"},
        "edit": {**of_message, "text": "hello"},
        "react": {**of_message, "emoji": "👍"},
        "withdraw": of_message,
        "poll": {"subject": room, "question": "Which?", "options": ["one", "two"]},
        "vote": {"room": room, "subject": f"poll:{SENDER}:1700000000001", "options": ["1"]},
        "show_typing": {"subject": room},
        "operate": {"subject": room, "call": "rename", "values": {}},
        "relink": {},
    }
    common = {} if kind in ("relink", "operate") else {"direct": False}
    authority = {} if kind == "relink" else {
        "authority": {"kind": "live_invocation", "id": line}}
    return {"id": str(uuid4()), "kind": kind, **bodies[kind], **common, **authority, **said}


#: What makes another effect of each kind under the same identity.
OTHERWISE: dict[str, dict[str, Any]] = {
    "send": {"text": "goodbye"}, "edit": {"text": "goodbye"}, "react": {"emoji": "🎉"},
    "withdraw": {"subject": "777000112"}, "poll": {"question": "Who?"}, "vote": {"options": ["0"]},
    "show_typing": {"thread": "7"}, "operate": {"call": "close"}, "relink": {},
}


def voice_act(kind: str, **said: Any) -> dict[str, Any]:
    """An operation of `kind` of the player and the voice on the Discord server."""
    room = {"room": ROOMS["discord"]}
    bodies: dict[str, dict[str, Any]] = {
        "say": {"media_type": "audio/mpeg", "audio": "bXAz"},
        "add": {**room, "accounts": [MEMBERS[0]], "wanted": "a song"},
        "go_past": room, "put_next": {**room, "position": 1}, "remove": {**room, "position": 1},
        "set_volume": {"percent": 40},
        "playback_event": {"event": "speech_finished", "generation": "earlier", "number": 1},
    }
    return {"id": f"made-up:{uuid4()}", "kind": kind, "subject": GUILD, **bodies[kind], **said}


#: What makes another effect of each of these under the same identity. The suite does each many
#: times in a row, which `clear`, `pause` and `resume` cannot be: a second one finds nothing to do.
VOICE_OTHERWISE: dict[str, dict[str, Any]] = {
    "say": {"audio": "bXA0"}, "add": {"wanted": "another song"}, "go_past": {"room": "1/2"},
    "put_next": {"position": 2}, "remove": {"position": 2}, "set_volume": {"percent": 41},
    "playback_event": {"number": 2},
}
