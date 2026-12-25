"""The smallest synthetic split for the Discord bridge: the real `DiscordBridge` graph over
disposable Postgres stores, a fake audio-controller and a fake Discord REST base that answer
the real wire protocols (wrong-call shapes included), and a client run through the real
`DiscordListener`. REST `/members` is a tripwire: member reads must never reach it. The app
side is the real `bridge_control`, recreated mid-test without touching the bridge's state.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import discord
import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.api import ContractName
from nora.domain.models import ConversationTarget
from nora.domain.ports import ResolvedTrack, SpeakResult
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.music_queue import SqlMusicQueueStore
from nora.infra.sql.music_session import SqlMusicSessionStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.operations import BridgeActionRecords
from nora.platform.bridge.service import (
    DurableActionService,
    JournalCaptureSink,
    JournalPublisher,
    receipt_intent_ids,
)
from nora.platform.bridge.serving import NORA, Beside
from nora.platform.discord import bridge_app
from nora.platform.discord.bridge_app import (
    ACTIONS,
    DiscordBridge,
    DiscordRestActionService,
)
from nora.platform.discord.bridge_control import (
    BridgeControlClient,
    BridgeDiscordAdapter,
    BridgeMusicTool,
    Voiced,
)
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.voice import CONTROLLER, PLAYER_CALLS, VoicePlayer, player_part
from nora.web.v1.services import Services, issue_service_credential
from tests.fakes import (
    FakeDiscordChannel,
    FakeDiscordClient,
    FakeDiscordGuild,
    FakeDiscordMember,
)
from tests.voice_worlds import OWNER_CREDENTIAL, FakeVoiceController

CREDENTIAL, RECOGNISER = issue_service_credential()
CONTROLLER_CREDENTIAL, CONTROLLER_RECOGNISER = issue_service_credential()
SERVICES = Services([
    (replace(NORA, contracts=NORA.contracts | {ContractName.VOICE},
             kinds=NORA.kinds | PLAYER_CALLS), RECOGNISER),
    (CONTROLLER, CONTROLLER_RECOGNISER)])
ACCOUNT = "it-account"
GUILD = "100000000000000001"
TEXT_CHANNEL = "100000000000000002"
VOICE_CHANNEL = "100000000000000003"
MEMBER = "100000000000000004"
ANNOUNCE = "100000000000000006"
ANNOUNCE_2 = "100000000000000007"
CONV = f"{GUILD}/{TEXT_CHANNEL}"

TRACK = ResolvedTrack(
    title="Track A", stream_url="https://cdn.example/a.opus",
    duration_seconds=180, source="youtube", source_id="a",
    locator="yt:a")
TRACK_B = ResolvedTrack(
    title="Track B", stream_url="https://cdn.example/b.opus",
    duration_seconds=120, source="youtube", source_id="b",
    locator="yt:b")


def _discord_rest_app(state: dict) -> web.Application:
    """Discord REST as Discord answers it; the members list is a tripwire nothing may read."""

    async def members(req: web.Request) -> web.Response:
        state["member_reads"].append(req.match_info["guild_id"])
        return web.json_response([
            {"user": {"id": MEMBER, "username": "alice", "global_name": "Alice", "bot": False},
             "nick": "Guild Alice"},
            {"user": {"id": "100000000000000005", "username": "bob",
                      "bot": False}, "nick": None},
        ])

    async def post_message(req: web.Request) -> web.Response:
        if req.content_type == "multipart/form-data":
            reader = await req.multipart()
            async for part in reader:
                content = await part.read()
                if part.filename:
                    state.setdefault("uploads", []).append({
                        "name": part.name, "filename": part.filename,
                        "media_type": part.headers.get("Content-Type"),
                        "content": content,
                    })
        state["posts"].append((req.match_info["channel_id"], req))
        return web.json_response({"id": "777000111"}, status=201)

    async def react(req: web.Request) -> web.Response:
        state["reacts"].append((req.method, req.path))
        return web.Response(status=204)

    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.router.add_get("/guilds/{guild_id}/members", members)
    app.router.add_post("/channels/{channel_id}/messages", post_message)
    app.router.add_put(
        "/channels/{c}/messages/{m}/reactions/{e}/@me", react)
    app.router.add_delete(
        "/channels/{c}/messages/{m}/reactions/{e}/@me", react)
    return app


class _StubSource:
    """`TrackSource` shaped to the port: resolve by query AND by locator
    (the lazy re-resolve at play time looks the track up by `locator`)."""

    def __init__(self, tracks: dict[str, ResolvedTrack]) -> None:
        self._tracks = tracks
        self.resolves: list[str] = []

    async def resolve(self, *, query_or_url: str):
        self.resolves.append(query_or_url)
        found = self._tracks.get(query_or_url)
        return [] if found is None else [found]

    async def related(self, *, locator: str):
        return []


class _StubSpeaker:
    async def speak(self, *, text: str) -> SpeakResult:
        return SpeakResult(
            available=True, audio=b"pcm-bytes", media_type="audio/wav")


class _StubProducer:
    """The `StreamProducer` seam `JournalPublisher` writes through — the
    enqueue receipt it returns is the contract's `(stream_id,
    canonical_id)` pair; no Redis needed to prove journal→publish order."""

    def __init__(self) -> None:
        self.enqueued: list[str] = []

    async def enqueue(self, env) -> tuple[str, str]:
        self.enqueued.append(env.event_id)
        return ("0-1", env.event_id)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The whole synthetic split, built the way `deploy/discord-bridge/
    entry.py` builds it — minus only real Discord, real Redis and real DNS."""
    # `CommandTree.sync` IS the Discord HTTP call — the one seam a fake
    # Gateway cannot serve. Registration itself is asserted on the tree.
    syncs: list[int] = []

    async def _sync(self):
        syncs.append(int(time.time() * 1000))

    monkeypatch.setattr(discord.app_commands.CommandTree, "sync", _sync)

    rest_state = {"member_reads": [], "posts": [], "reacts": []}

    guild = FakeDiscordGuild(int(GUILD))
    text = FakeDiscordChannel(int(TEXT_CHANNEL), "general", guild, 0)
    voice = FakeDiscordChannel(int(VOICE_CHANNEL), "voice", guild, 2)
    announce = FakeDiscordChannel(int(ANNOUNCE), "announce", guild, 0)
    announce_2 = FakeDiscordChannel(int(ANNOUNCE_2), "announce-2", guild, 0)
    guild.channels.extend([text, voice, announce, announce_2])
    member = guild.add_member(
        FakeDiscordMember(int(MEMBER), voice=SimpleNamespace(channel=voice)))
    voice.members.append(member)
    client = FakeDiscordClient([guild])

    return {
        "controller": FakeVoiceController(GUILD), "rest_state": rest_state,
        "guild": guild, "text": text, "voice": voice,
        "announce": announce, "announce_2": announce_2,
        "member": member, "client": client, "syncs": syncs, "tmp": tmp_path,
    }


@pytest.fixture
async def bridge(world, clean_pg_url):
    """The real bridge graph — disposable Postgres stores, real
    hub/manager/consumer, the real read/send implementations — served by a
    real aiohttp TestServer so every app-side call crosses a socket."""
    engine = create_sql_engine(clean_pg_url)
    controller = TestServer(world["controller"].app())
    await controller.start_server()
    rest = TestServer(_discord_rest_app(world["rest_state"]))
    await rest.start_server()
    ctrl_url = str(controller.make_url("")).rstrip("/")
    rest_url = str(rest.make_url("")).rstrip("/")

    hub = VoiceControllerHub({GUILD: VoiceControllerClient(ctrl_url, OWNER_CREDENTIAL)})
    manager = MusicPlayerManager(
        queue_store=SqlMusicQueueStore(engine),
        session_store=SqlMusicSessionStore(engine),
        track_source=_StubSource({"song-a": TRACK, TRACK.locator: TRACK,
                                  "song-b": TRACK_B, TRACK_B.locator: TRACK_B}),
        idle_timeout_seconds=300.0,
        spawn=asyncio.ensure_future,
        playback_probe=hub.expected_playback_id,
        read_playback=hub.read_playback,
        generation_probe=hub.generation_for,
        drop_voice_session=hub.drop,
        exit_voice_session=hub.exit,
        room_probe=hub.channel_for,
    )
    journal = Journal(world["tmp"] / "journal.jsonl")
    # The projection is a MUTABLE dict read through `lambda: projection`
    # — the bridge resolves it fresh per call, so tests flip it mid-run
    # exactly the way the publisher rewriting the file does.
    projection: dict = {
        "revision": 7, "enabled": True, "rooms": [CONV],
        "room_receipt_senders": {CONV: [MEMBER]},
        "dm_allowed_senders": [],
        "music_channels": {GUILD: ANNOUNCE},
    }
    producer = _StubProducer()
    publisher = JournalPublisher(journal=journal, producer=producer)
    bridge = DiscordBridge(
        services=SERVICES, account_key=ACCOUNT,
        client=world["client"],
        bot_token="it-bot-token",  # noqa: S106 — a synthetic fixture token
        api_base=rest_url,
        correlation_key=b"\x11" * 32, key_version=1,
        custody_dir=world["tmp"] / "custody",
        projection=lambda: projection,
        capture=JournalCaptureSink(journal=journal, publisher=publisher),
        publisher=publisher,
        journal=journal,
        manager=manager, hub=hub,
        voice_guild_ids=frozenset({GUILD}),
    )
    player = VoicePlayer(
        tool=bridge.tool, manager=manager, hub=hub, rooms=bridge.admitted_rooms,
        admits=bridge.admit_requester)
    # `entry.py`'s attach: the shared durable action service wrapping the
    # REAL REST executor — the same collaborator seats entry wires.
    bridge.attach(records=BridgeActionRecords(DurableActionService(
        store=SqlBridgeStore(engine), platform="discord",
        account_key=ACCOUNT,
        execute=DiscordRestActionService(bridge).run,
        receipt_intents=lambda: receipt_intent_ids(journal),
        ops=ACTIONS), source="discord-bridge"), beside=Beside(*player_part(
            player, records=world["tmp"] / "voice-operations.sqlite", source="discord-bridge")))
    (world["tmp"] / "custody").mkdir()
    server = TestServer(bridge.routes())
    await server.start_server()
    world["endpoint"] = BridgeEndpoint(
        base_url=str(server.make_url("")).rstrip("/"), token=CREDENTIAL)
    world.update(bridge=bridge, manager=manager, hub=hub,
                 journal=journal, engine=engine,
                 controller_server=controller, rest_server=rest,
                 projection=projection, producer=producer)
    yield world
    await bridge.close()
    if manager._watch._task is not None:
        manager._watch._task.cancel()
    await engine.dispose()
    await controller.close()
    await rest.close()
    await server.close()


def _app_side(world) -> tuple[BridgeControlClient, BridgeDiscordAdapter]:
    """One 'app' — the real forwarding layer. Constructed, stopped and
    constructed again mid-test: recreation must leave the bridge's graph
    untouched."""
    control = BridgeControlClient(world["endpoint"], voice_seconds=5.0)
    adapter = BridgeDiscordAdapter(
        delegate=BridgeAdapter("discord", world["endpoint"]),
        control=control, speaker=_StubSpeaker())
    return control, adapter


class _App:
    """Nora's side of it: the player's tools, and what a controller sends beside them."""

    def __init__(self, world) -> None:
        self.control, self.adapter = _app_side(world)
        self.tool = BridgeMusicTool(control=self.control)
        self._world = world

    async def play(self, wanted: str, *, room: str = CONV, senders=(MEMBER,)) -> str:
        told = await self.tool.play(
            conversation_id=room, sender_ids=frozenset(senders), query_or_url=wanted)
        self.last = told
        return told.status

    async def report(self, event: str, **said) -> dict:
        async with BridgeCalls(BridgeEndpoint(
                self._world["endpoint"].base_url, CONTROLLER_CREDENTIAL)) as calls:
            outcome, item = await calls.submit(
                {"kind": "playback_event", "subject": GUILD, "event": event, "number": 1, **said},
                contract="voice")
        return {"outcome": outcome, **item}


@pytest.fixture
async def app(bridge):
    one = _App(bridge)
    yield one
    await one.control.close()
    await one.adapter.close()


async def test_the_bridge_owns_the_whole_graph_while_the_app_proxies(bridge, app):
    world = bridge
    controller = world["controller"]
    client = world["client"]

    # --- the gateway connects; the whole ready-path runs on THIS client ---
    await world["bridge"].start()
    assert world["bridge"].current_client() is client
    assert world["bridge"].self_id == "999999999"
    # The slash tree registered `/music` AND `/discord` on THIS client's
    # tree — with no app process anywhere in the test.
    tree = client._connection._command_tree
    names = {c.name for c in tree.get_commands()}
    assert {"music", "discord"} <= names
    assert world["syncs"], "the tree was never synced"
    # Boot adoption asked the controller; it reported disconnected, so the
    # bridge holds NO session and never invented one.
    assert world["hub"].session_for(GUILD) is None
    assert controller.asked == []

    # --- shared reads, from the bridge, over the live cache --------------
    calls = BridgeCalls(world["endpoint"])
    before = int(time.time() * 1000)
    told = await calls.all_of("activity", kind="in_voice", people=[MEMBER])
    assert [(item["id"], item["room"]) for item in told.items] == [
        (MEMBER, {"id": f"{GUILD}/{VOICE_CHANNEL}", "name": "voice"})]
    assert told.observed_ms >= before
    told = await calls.all_of("activity", kind="online", people=[MEMBER])
    assert [(item["id"], item["state"]) for item in told.items] == [(MEMBER, "online")]
    told = await calls.all_of("rooms", within=GUILD)
    assert {item["id"]: (item["name"], item["threads"], item["category"])
            for item in told.items} == {
        CONV: ("general", [], None), f"{GUILD}/{ANNOUNCE}": ("announce", [], None),
        f"{GUILD}/{ANNOUNCE_2}": ("announce-2", [], None)}
    told = await calls.all_of("members", room=CONV)
    assert [MEMBER] in [item["accounts"] for item in told.items]
    assert world["rest_state"]["member_reads"] == []

    # --- a song asked for: the bridge alone looks who is in the voice room,
    # joins it, finds the song and plays it --------------------------------
    assert await app.play("song-a") == "ok"
    assert app.last.title == "Track A"
    assert [one.room for one in controller.did("join")] == [VOICE_CHANNEL]
    (played,) = controller.did("play")
    assert (played.run, played.address) == (controller.run, TRACK.stream_url)
    told = await app.control.player(GUILD)
    assert (told["run"], told["room"], told["state"]) == (
        controller.run, {"id": VOICE_CHANNEL, "name": None}, "playing")

    # A second one waits behind the first, on the same connection.
    assert await app.play("song-b") == "ok"
    assert app.last.queued is True
    assert len(controller.did("join")) == 1

    # --- a song that ended moves the persisted queue on, once however often
    # it is told ------------------------------------------------------------
    first = controller.playback
    for _ in range(2):
        told = await app.report("track_finished", id="ev-1", generation=controller.run,
                                playback=first)
        assert told["outcome"] == "complete"
    assert [one.address for one in controller.did("play")] == [
        TRACK.stream_url, TRACK_B.stream_url]

    # --- "the app returns": a NEW forwarding layer over the same bridge --
    control, adapter = _app_side(world)
    tool = BridgeMusicTool(control=control)
    status = await tool.status(conversation_id=CONV)
    assert status.status == "ok"
    assert status.title == "Track B"

    # Bounded speech rides the SAME controller generation the play used.
    target = ConversationTarget(
        platform="discord", conversation_id=CONV,
        conversation_type="group", voice=True, voice_room=controller.room)
    result = await adapter.send(target=target, text="spoken reply")
    assert result.ok is True
    (said,) = controller.did("say")
    assert (said.run, said.audio) == (controller.run, "cGNtLWJ5dGVz")

    # --- inbound capture: journal-first, projection-gated ----------------
    raw = SimpleNamespace(
        id=10**17 + 5, content="hello room", attachments=[], stickers=[],
        mentions=[], reference=None,
        author=SimpleNamespace(id=int(MEMBER), display_name="Alice"),
        channel=world["text"], guild=world["guild"],
    )
    await world["bridge"]._capture_message(raw)
    # `start()`'s preflight left a probe record — envelopes are the payload.
    records = [r for r in world["journal"].recover() if "envelope" in r]
    assert len(records) == 1
    env = records[0]["envelope"]
    assert env["platform"] == "discord" and env["account_key"] == ACCOUNT
    assert env["conversation_id"] == CONV and env["admission_rev"] == 7
    # ...and the ONE publisher drained it to the stream, in order — a
    # separate task woken by the sink, so let it publish.
    for _ in range(200):
        if world["producer"].enqueued:
            break
        await asyncio.sleep(0.05)
    assert world["producer"].enqueued == [env["event_id"]]

    # --- fail-closed controls: a dead client is UNAVAILABLE, never empty --
    await client.close()  # the gateway dropped; the cache is unreadable
    assert await calls.all_of("activity", kind="in_voice", people=[MEMBER]) is None
    assert await calls.all_of("rooms", within=GUILD) is None
    await calls.close()
    assert await app.play("song-a") == "unavailable"
    await control.close()


async def test_a_lost_connection_is_given_up_and_the_next_one_is_spoken_on(bridge, app):
    world, controller = bridge, bridge["controller"]
    await world["bridge"].start()
    await app.play("song-a")
    first = controller.run
    controller.restart(connected=False)

    for _ in range(2):
        told = await app.report("connection_lost", id="ev-lost", generation=first)
        assert told["outcome"] == "complete"
    assert world["hub"].session_for(GUILD) is None
    # Nothing is said without a connection, and she is told so for certain.
    told = await app.control.speech(GUILD, first, b"pcm", "audio/wav")
    assert (told.ended, told.reason) == (Voiced.REFUSED, "earlier_run")

    assert await app.play("song-b") == "ok"
    told = await app.control.speech(GUILD, controller.run, b"pcm", "audio/wav")
    assert told.ended is Voiced.DONE
    assert [one.run for one in controller.did("say")] == [controller.run]
    assert controller.run != first


@pytest.mark.parametrize("mime,filename", [
    ("image/png", "generated.png"),
    ("video/mp4", "generated.mp4"),
    ("audio/mpeg", "generated.mp3"),
    ("audio/ogg", "generated.ogg"),
    ("application/pdf", "generated.pdf"),
    ("application/octet-stream", "generated.bin"),
])
async def test_a_file_is_sent_by_the_real_sender_into_a_thread(bridge, mime, filename):
    world = bridge
    await world["bridge"].start()

    # A real send through custody, the action route and the REAL DiscordSender into an open thread
    # of the room; the owner gate is the REAL `validate_owner` over a pending outbound audit row.
    thread = FakeDiscordChannel(999888, "a-thread", world["guild"], 11)
    thread.parent_id = int(TEXT_CHANNEL)
    world["guild"].threads.append(thread)
    key, payload = str(uuid4()), b"generated-media" * 100_000
    calls = BridgeCalls(world["endpoint"])
    await calls.put_file(key, payload)
    async with world["engine"].begin() as conn:
        rid = int((await conn.execute(sa.insert(MESSAGES).values(
            platform="discord", conversation_id=CONV,
            conversation_type="group", sender_id="999999999", ts=1,
            body="pending", is_nora=1, delivery_status="pending",
            raw_json=json.dumps({"tag_id": "t-1"}))
            .returning(MESSAGES.c.id))).scalar_one())
    outcome, item = await calls.submit({
        "id": "live:test:1", "kind": "send",
        "authority": {"kind": "live_invocation", "id": str(rid)},
        "subject": CONV, "direct": False, "thread": "999888", "text": "posted reply",
        "mentions": [{"start": 0, "length": 5, "account": MEMBER}],
        "attachments": [{"key": key, "name": filename, "media_type": mime}]})
    await calls.close()
    assert (outcome, item["messages"]) == ("complete", ["777000111"])
    # The post went to the THREAD's channel id, as DiscordSender routes it.
    channel_id, _req = world["rest_state"]["posts"][-1]
    assert channel_id == "999888"
    assert world["rest_state"]["uploads"][-1] == {
        "name": "files[0]", "filename": filename,
        "media_type": mime, "content": payload,
    }


async def test_each_caller_reaches_its_own_kinds_and_nothing_else(bridge, app):
    await bridge["bridge"].start()
    body = {"id": "x", "subject": GUILD}
    event = {**body, "kind": "playback_event", "event": "connection_lost", "number": 1,
             "generation": "g"}
    clear = {**body, "kind": "clear", "room": CONV}
    for credential, said, status in (
            (CREDENTIAL, event, 404), (CONTROLLER_CREDENTIAL, clear, 404),
            (issue_service_credential()[0], clear, 401)):
        async with BridgeCalls(BridgeEndpoint(
                bridge["endpoint"].base_url, credential)) as calls:
            with pytest.raises(BridgeUnavailableError) as refused:
                await calls.submit(said, contract="voice")
        assert refused.value.status == status


def _interaction(
    world, *, user_id: str = MEMBER, channel=None, guild_id: str | None = GUILD,
) -> SimpleNamespace:
    """A slash-interaction shaped object: what `interaction_check` reads —
    guild/channel/user plus `response.send_message` recording the denial
    reply the check leaves."""
    sent: list = []
    ch = channel if channel is not None else world["text"]
    return SimpleNamespace(
        guild_id=int(guild_id) if guild_id else None,
        channel=ch if guild_id else None,
        channel_id=int(ch.id) if guild_id else None,
        user=SimpleNamespace(id=int(user_id)),
        response=SimpleNamespace(send_message=AsyncMock(
            side_effect=lambda *a, **k: sent.append((a, k)))),
        _sent=sent)


async def test_music_is_asked_for_only_where_and_by_whom_the_projection_admits(bridge, app):
    """A grant to write to her alone, `dm_allowed_senders`, admits nobody in a room."""
    world, elsewhere = bridge, f"{GUILD}/100000000000000099"
    await world["bridge"].start()
    projection = world["projection"]

    async def refused(**said) -> str:
        assert await app.play("song-a", **said) == "unavailable"
        assert app.last.uncertain is False
        async with BridgeCalls(world["endpoint"]) as calls:
            return (await calls.operation(world["controller_asks"][-1], contract="voice"))["reason"]

    submit, world["controller_asks"] = app.control.calls.submit, []

    async def _noted(operation, **said):
        world["controller_asks"].append(operation["id"])
        return await submit(operation, **said)

    app.control.calls.submit = _noted

    projection["enabled"] = False
    assert await refused() == "room_not_admitted"
    projection["enabled"] = True
    assert await refused(room=elsewhere) == "room_not_admitted"
    projection["room_receipt_senders"][CONV] = ["100000000000000005"]
    assert await refused() == "asker_not_admitted"
    projection["dm_allowed_senders"] = [MEMBER]
    assert await refused() == "asker_not_admitted"
    projection["dm_allowed_senders"] = []
    assert (await app.tool.stop(conversation_id=elsewhere)).status == "unavailable"
    assert world["controller"].asked == []

    for granted in (["*"], [MEMBER]):
        projection["room_receipt_senders"][CONV] = granted
        assert await app.play("song-a") == "ok"


async def test_slash_commands_answer_to_the_projection_not_the_allowlist(bridge):
    """The tree-wide `interaction_check` gates guild+channel+requester off
    the CURRENT projection — every command on the tree, no parallel
    per-handler checks."""
    world = bridge
    await world["bridge"].start()
    b = world["bridge"]
    tree = world["client"]._connection._command_tree
    # The ONE seam — installed on the tree, covering /music AND /discord.
    assert tree.interaction_check == b._slash_admission

    # Granted member in the admitted room → the command may run.
    assert await b._slash_admission(_interaction(world)) is True

    # A member without the room's sender grant → denied + ephemeral reply
    # (they are in `dm_allowed_senders` below — the DM list is NOT the
    # group allowlist).
    world["projection"]["dm_allowed_senders"] = ["100000000000000005"]
    denied = _interaction(world, user_id="100000000000000005")
    assert await b._slash_admission(denied) is False
    assert denied.response.send_message.called

    # A thread resolves to its PARENT room — admitted.
    thread = FakeDiscordChannel(100000000000000020, "t", world["guild"], 11)
    thread.parent_id = int(TEXT_CHANNEL)
    world["guild"].threads.append(thread)
    assert await b._slash_admission(_interaction(world, channel=thread)) is True

    # A channel the projection does not name → denied even though the
    # guild is on the voice allow-list.
    other = FakeDiscordChannel(100000000000000021, "other", world["guild"], 0)
    world["guild"].channels.append(other)
    assert await b._slash_admission(
        _interaction(world, channel=other)) is False

    # Disabled projection → nothing admitted.
    world["projection"]["enabled"] = False
    assert await b._slash_admission(_interaction(world)) is False
    world["projection"]["enabled"] = True

    # DM → denied with the existing server line.
    dm = _interaction(world, guild_id=None)
    assert await b._slash_admission(dm) is False
    assert dm._sent[0][0][0].endswith("not a DM.")


async def test_music_channel_routing_follows_the_current_projection(bridge, app):
    """`music_channels[guild]` out of the CURRENT projection drives the
    announcement destination — before AND after an app-side proxy
    recreation and a policy change; an absent map falls back to where
    the session started."""
    world = bridge
    await world["bridge"].start()

    async def play(query: str) -> None:
        assert await app.play(query) == "ok"

    async def skip() -> None:
        assert (await app.tool.skip(conversation_id=CONV)).status == "ok"

    # Queue A + B; the skip's "now playing" announcement routes to the
    # PROJECTION's channel, not the room it was summoned from.
    await play("song-a")
    await play("song-b")
    await skip()
    world["announce"].send.assert_called()
    assert "Track B" in world["announce"].send.call_args.args[0]
    world["text"].send.assert_not_called()

    # "The app" recreates its proxy — and policy rewires the channel mid-
    # flight; the next announcement reads the CURRENT projection.
    control, _adapter = _app_side(world)
    world["projection"]["music_channels"][GUILD] = ANNOUNCE_2
    world["announce"].send.reset_mock()
    await play("song-a")
    await skip()
    world["announce_2"].send.assert_called()
    assert "Track A" in world["announce_2"].send.call_args.args[0]
    world["announce"].send.assert_not_called()

    # An absent map is the EXISTING fallback — the room the session
    # started in (CONV's channel).
    world["projection"].pop("music_channels")
    world["text"].send.reset_mock()
    world["announce_2"].send.reset_mock()
    await play("song-b")
    await skip()
    world["text"].send.assert_called()
    assert "Track B" in world["text"].send.call_args.args[0]
    world["announce_2"].send.assert_not_called()
    await control.close()


async def test_nothing_is_captured_half_when_there_is_nowhere_to_keep_it(bridge):
    world, b = bridge, bridge["bridge"]
    await b.start()
    b._capture_sink = None
    await b._capture_message(SimpleNamespace(
        id=10**17 + 9, content="held", attachments=[], stickers=[],
        mentions=[], reference=None,
        author=SimpleNamespace(id=int(MEMBER), display_name="Alice"),
        channel=world["text"], guild=world["guild"]))
    # The preflight probe is journaled; the held event must NOT be.
    assert [r for r in world["journal"].recover() if "envelope" in r] == []


async def test_a_bridge_without_a_ledger_does_not_serve(world):
    bridge = DiscordBridge(services=SERVICES, account_key=ACCOUNT, client=world["client"])
    with pytest.raises(RuntimeError):
        bridge.routes()


class _Emoji:
    """`PartialEmoji`'s two str() shapes — `name` for unicode, `name:id`
    for custom — the value `Touch.emoji` and the frame fingerprint share."""
    def __init__(self, name: str, eid: int | None = None) -> None:
        self.name = name
        self.id = eid

    def __str__(self) -> str:
        return f"{self.name}:{self.id}" if self.id else self.name


async def test_clockless_transitions_get_distinct_durable_identities(bridge):
    """Finding 2 at the real capture seam: generated Gateway reaction
    dispatches flow `_record_wire_frame` (the socket boundary, where `s`
    still rides) then `_capture_touch` (the parsed surface the listener
    calls) — the same order discord.py dispatches them. Wire-identified
    transitions stay distinct across add/remove/add, an at-least-once
    redelivery of the SAME frame keeps ONE identity, and a frame-less
    event resolves through the journal's own durable ledger."""
    world = bridge
    await world["bridge"].start()
    b = world["bridge"]
    journal = world["journal"]
    # The wire boundary needs the session the gateway established — the
    # fake client gains the `ws` attribute the real discord.py client has.
    world["client"].ws = SimpleNamespace(session_id="it-sess-1")

    target = 10**17 + 9
    d = {"channel_id": TEXT_CHANNEL, "message_id": target,
         "user_id": MEMBER, "emoji": {"name": "\U0001F44D", "id": None},
         "type": 0}

    def reaction() -> SimpleNamespace:
        return SimpleNamespace(
            guild_id=int(GUILD), user_id=int(MEMBER), message_id=target,
            channel_id=int(TEXT_CHANNEL), emoji=_Emoji("\U0001F44D"),
            type=SimpleNamespace(value=0))

    # add → remove → add on the wire: three real dispatches (s 21/22/23).
    for t, s, kind in (("MESSAGE_REACTION_ADD", 21, "reaction_add"),
                       ("MESSAGE_REACTION_REMOVE", 22, "reaction_remove"),
                       ("MESSAGE_REACTION_ADD", 23, "reaction_add")):
        await b._record_wire_frame({"t": t, "s": s, "d": dict(d)})
        await b._capture_touch(kind, reaction())
    envs = [Envelope.from_fields(r["envelope"])
            for r in journal.recover() if "envelope" in r]
    assert len(envs) == 3
    assert len({e.event_id for e in envs}) == 3
    # The transition ledger rides the same journal records — durable, and
    # continuing the sequence a later frame-less event must see.
    transitions = [r["transition"] for r in journal.recover()
                   if "transition" in r]
    assert [t["state"] for t in transitions] == ["add", "remove", "add"]

    # At-least-once redelivery of the SAME frame — same session, same s —
    # keeps the SAME identity: the queue's dedupe suppresses it downstream.
    await b._record_wire_frame(
        {"t": "MESSAGE_REACTION_ADD", "s": 21, "d": dict(d)})
    await b._capture_touch("reaction_add", reaction())
    envs = [Envelope.from_fields(r["envelope"])
            for r in journal.recover() if "envelope" in r]
    assert len(envs) == 4
    assert envs[3].event_id == envs[0].event_id

    # A frame-less parsed event whose observation DISAGREES with the
    # recorded state is the reconnect-replay ambiguity, nothing provably
    # not a delayed old transition (docs/design/platform/README.md)
    # — retained as journal evidence, never published under a minted seq.
    b._frames.clear()
    await b._capture_touch("reaction_remove", reaction())
    envs = [Envelope.from_fields(r["envelope"])
            for r in journal.recover() if "envelope" in r]
    assert len(envs) == 4                     # nothing new published
    ambiguous = [r["ambiguous"] for r in journal.recover()
                 if "ambiguous" in r]
    assert len(ambiguous) == 1 and ambiguous[0]["state"] == "remove"

    # A frame-less SAME-state callback is an identical redelivery: it
    # resolves to the upstream identity its transition committed under —
    # here the s=21 redelivery's `g:` (the ledger's latest for this state).
    await b._capture_touch("reaction_add", reaction())
    envs = [Envelope.from_fields(r["envelope"])
            for r in journal.recover() if "envelope" in r]
    assert len(envs) == 5
    assert envs[4].event_id == envs[3].event_id   # the s=21 g: identity

    # A delete names the message it removes — the durable identity is the
    # target, and a second delete of a DIFFERENT message never collides.
    for mid in (target, target + 1):
        await b._capture_touch("delete", SimpleNamespace(
            guild_id=int(GUILD), message_id=mid,
            channel_id=int(TEXT_CHANNEL)))
    envs = [Envelope.from_fields(r["envelope"])
            for r in journal.recover() if "envelope" in r]
    assert len(envs) == 7
    deletes = [e for e in envs if e.kind == "delete"]
    assert deletes[0].event_id != deletes[1].event_id


@pytest.mark.parametrize("step", ["register_music_commands", "resume_persisted_sessions"])
async def test_a_step_that_fails_when_discord_is_ready_stops_none_after_it(
        bridge, monkeypatch, step):
    """Or every event of a controller is refused for as long as the process runs."""
    monkeypatch.setattr(bridge_app, step, AsyncMock(side_effect=RuntimeError("a fault")))

    await bridge["bridge"].on_gateway_ready()

    assert bridge["hub"].adopted
    assert bridge["manager"]._watch._task is not None
