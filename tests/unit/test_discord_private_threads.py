"""A private Discord thread is never admitted: nothing from it reaches the bridge's journal, no
command there runs, no effect lands in it and no read names it. Each refusal is paired with the
same path admitting an open thread or a forum post, cached or resolved from Discord itself."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord
import pytest
from aiohttp import web

from nora.domain.models import ConversationTarget
from nora.domain.ports import PlatformIdentity
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.platform.discord.adapter import DiscordAdapter
from nora.platform.discord.bridge_app import DiscordBridge, DiscordRestActionService
from nora.platform.discord.listener import DiscordListener
from nora.platform.discord.music_notify import make_notify
from tests.fakes import FakeDiscordChannel, FakeDiscordClient, FakeDiscordGuild

GUILD, ROOM, FORUM = "100000000000000011", "100000000000000022", "100000000000000023"
THREAD, MEMBER, TARGET = "100000000000000033", "100000000000000044", "100000000000000055"
CONV = f"{GUILD}/{ROOM}"
PRIVATE, PUBLIC = 12, 11


class _Client(FakeDiscordClient):
    """The cache holds what the guild lists; Discord answers for `remote` (an archived thread)
    and refuses the rest as it refuses a thread the bot cannot see."""

    def __init__(self, guilds: list[FakeDiscordGuild], remote: dict[int, Any]) -> None:
        super().__init__(guilds)
        self.remote = remote

    async def fetch_channel(self, channel_id: int) -> Any:
        if channel_id not in self.remote:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no access")
        return self.remote[channel_id]


class _Producer:
    async def enqueue(self, env: Any) -> tuple[str, str]:
        return "1-1", env.event_id


def _thread(guild: FakeDiscordGuild, kind: int, parent: str = ROOM) -> FakeDiscordChannel:
    thread = FakeDiscordChannel(int(THREAD), "a-thread", guild, kind)
    thread.parent_id = int(parent)
    thread.fetch_message = AsyncMock(return_value=SimpleNamespace(id=7, edit=AsyncMock()))
    return thread


def _world(tmp_path, kind: int, *, cache: str = "cached", parent: str = ROOM, **kw: Any):
    """A real bridge and journal; `cache`: cached, archived (only Discord knows it), unreadable."""
    guild = FakeDiscordGuild(int(GUILD))
    guild.channels += [FakeDiscordChannel(int(ROOM), "general", guild, 0),
                       FakeDiscordChannel(int(FORUM), "help", guild, 15)]
    thread = _thread(guild, kind, parent)
    if cache == "cached":
        guild.threads.append(thread)
    client = _Client([guild], {int(THREAD): thread} if cache == "archived" else {})
    journal = Journal(tmp_path / "journal.jsonl")
    publisher = JournalPublisher(journal=journal, producer=_Producer())
    bridge = DiscordBridge(
        api_token="t", account_key="acct", client=client,  # noqa: S106 — fixture secret
        correlation_key=b"\x22" * 32,
        projection=lambda: {"revision": 1, "enabled": True,
                            "rooms": [CONV, f"{GUILD}/{FORUM}"],
                            "room_receipt_senders": {CONV: [MEMBER]}},
        capture=JournalCaptureSink(journal=journal, publisher=publisher),
        publisher=publisher, journal=journal, **kw)
    return bridge, journal, thread


def _message(channel: Any, *, edited: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        id=int(TARGET), content="hello", attachments=[], stickers=[], mentions=[],
        reference=None, poll=None, message_snapshots=None, embeds=[],
        edited_at=datetime(2026, 1, 1, tzinfo=UTC) if edited else None,
        author=SimpleNamespace(id=int(MEMBER), display_name="someone"),
        channel=channel, guild=SimpleNamespace(id=int(GUILD)))


def _raw(**kw: Any) -> SimpleNamespace:
    return SimpleNamespace(guild_id=int(GUILD), channel_id=int(THREAD), message_id=int(TARGET),
                           user_id=int(MEMBER), **kw)


def _raw_thread(thread: FakeDiscordChannel) -> SimpleNamespace:
    kind = discord.ChannelType(thread.type.value)
    return SimpleNamespace(
        guild_id=int(GUILD), thread_id=int(THREAD), parent_id=thread.parent_id, thread_type=kind,
        data={"guild_id": GUILD, "id": THREAD, "parent_id": str(thread.parent_id),
              "type": kind.value, "name": "a-thread", "thread_metadata": {"archived": True}})


def _partial() -> SimpleNamespace:
    """A message's channel when the cache misses it: an id and no type, as discord.py builds it."""
    return SimpleNamespace(id=int(THREAD), type=None)


# Each event hands the bridge what discord.py would: a message carries its channel object (typed
# when cached, partial when not); raw events name only the channel id.
EVENTS = {
    "message": lambda b, ch, t: b._capture_message(_message(ch)),
    "edit": lambda b, ch, t: b._capture_edit(_message(ch, edited=True)),
    "reaction": lambda b, ch, t: b._capture_touch("reaction_add", _raw(
        emoji="\U0001F44D", type=SimpleNamespace(value=0))),
    "deletion": lambda b, ch, t: b._capture_touch("delete", _raw()),
    "poll vote": lambda b, ch, t: b._capture_observation("poll_vote_add", _raw(answer_id=1)),
    "reaction clear": lambda b, ch, t: b._capture_observation("reaction_clear_all", _raw()),
    "pin": lambda b, ch, t: b._capture_observation("pins_update", (t, None)),
    "thread created": lambda b, ch, t: b._capture_observation("thread_create", t),
    "thread updated": lambda b, ch, t: b._capture_observation("thread_update", _raw_thread(t)),
    "thread deleted": lambda b, ch, t: b._capture_observation("thread_delete", _raw_thread(t)),
}
# Events that name only their channel, so an absent cache leaves the thread to be resolved.
CHANNEL_ONLY = ("message", "edit", "reaction", "deletion", "poll vote", "reaction clear")


async def _fire(bridge: DiscordBridge, kind: str, thread: Any, cache: str) -> None:
    await EVENTS[kind](bridge, thread if cache == "cached" else _partial(), thread)


def _refusals(metrics: Metrics) -> list[str]:
    """The reason of every counted refusal; a series carries nothing else."""
    head, tail = 'nora_discord_thread_refusals_total{reason="', '"} 1.0'
    return [line.removeprefix(head).removesuffix(tail)
            for line in metrics.render().splitlines()
            if line.startswith("nora_discord_thread_refusals_total{")]


def _rooms(journal: Journal) -> list[str]:
    """The room of every journal record: a published envelope or a retained ambiguous event."""
    return [Envelope.from_fields(r["envelope"]).conversation_id if "envelope" in r
            else r["ambiguous"]["conversation_id"] for r in journal.recover()]


@pytest.mark.parametrize("cache", ["cached", "archived"])
@pytest.mark.parametrize("kind", EVENTS)
async def test_nothing_from_a_private_thread_reaches_the_journal(tmp_path, kind, cache):
    metrics = Metrics()
    bridge, journal, thread = _world(tmp_path, PRIVATE, cache=cache, metrics=metrics)
    await _fire(bridge, kind, thread, cache)
    assert (journal.recover(), _refusals(metrics)) == ([], ["private"])


@pytest.mark.parametrize("cache", ["cached", "archived"])
@pytest.mark.parametrize("kind", EVENTS)
async def test_an_open_threads_events_reach_its_parent_room(tmp_path, kind, cache):
    bridge, journal, thread = _world(tmp_path, PUBLIC, cache=cache)
    await _fire(bridge, kind, thread, cache)
    assert _rooms(journal) and set(_rooms(journal)) == {CONV}


async def test_an_edit_waits_behind_its_messages_lookup(tmp_path):
    bridge, journal, thread = _world(tmp_path, PUBLIC, cache="archived")
    client, answer = bridge.current_client(), asyncio.Event()
    lookups: list[int] = []

    async def slow_first(channel_id: int) -> Any:
        lookups.append(channel_id)
        if len(lookups) == 1:
            await answer.wait()
        return thread

    client.fetch_channel = slow_first
    message = asyncio.create_task(bridge._capture_message(_message(_partial())))
    edit = asyncio.create_task(bridge._capture_edit(_message(_partial(), edited=True)))
    for _ in range(5):
        await asyncio.sleep(0)
    answer.set()
    await asyncio.gather(message, edit)
    edits = [Envelope.from_fields(r["envelope"]).message["edit_of"] is not None
             for r in journal.recover()]
    assert (edits, len(lookups)) == ([False, True], 1)


async def test_a_forum_post_reaches_the_forum_room(tmp_path):
    bridge, journal, thread = _world(tmp_path, PUBLIC, parent=FORUM)
    await bridge._capture_message(_message(thread))
    [record] = journal.recover()
    env = Envelope.from_fields(record["envelope"])
    assert (env.conversation_id, env.message["thread"]) == (f"{GUILD}/{FORUM}", THREAD)


@pytest.mark.parametrize("kind", CHANNEL_ONLY)
async def test_a_thread_whose_privacy_cannot_be_read_is_skipped_and_counted(tmp_path, kind):
    metrics = Metrics()
    bridge, journal, thread = _world(tmp_path, PUBLIC, cache="unreadable", metrics=metrics)
    await _fire(bridge, kind, thread, "unreadable")
    assert (journal.recover(), _refusals(metrics)) == ([], ["unknown"])


async def test_a_dropped_connection_during_the_lookup_reads_as_unknown(tmp_path):
    metrics = Metrics()
    bridge, journal, _ = _world(tmp_path, PUBLIC, cache="archived", metrics=metrics)
    bridge.current_client().fetch_channel = AsyncMock(side_effect=ConnectionResetError())
    await bridge._capture_message(_message(_partial()))
    assert (journal.recover(), _refusals(metrics)) == ([], ["unknown"])


async def test_an_ordinary_rooms_events_never_wait_on_a_lookup(tmp_path):
    bridge, journal, _ = _world(tmp_path, PUBLIC)
    client = bridge.current_client()
    client.get_channel = lambda channel_id: None
    client.fetch_channel = AsyncMock()
    await bridge._capture_message(_message(SimpleNamespace(id=int(ROOM), type=None)))
    await bridge._capture_touch("delete", SimpleNamespace(
        guild_id=int(GUILD), channel_id=int(ROOM), message_id=int(TARGET)))
    assert _rooms(journal) == [CONV, CONV]
    client.fetch_channel.assert_not_awaited()


@pytest.mark.parametrize("first", ["message", "thread updated"])
async def test_a_thread_seen_once_is_still_known_while_discord_reconnects(tmp_path, first):
    bridge, journal, thread = _world(tmp_path, PUBLIC)
    await _fire(bridge, first, thread, "cached")
    seen = len(_rooms(journal))
    bridge._channels._client_getter = lambda: None
    await bridge._capture_message(_message(_partial()))
    assert _rooms(journal)[seen:] == [CONV]
    assert (await bridge._place(GUILD, THREAD)).refused is None


def _interaction(thread: Any) -> SimpleNamespace:
    return SimpleNamespace(
        guild_id=int(GUILD), channel_id=int(THREAD), channel=thread, id=9,
        user=SimpleNamespace(id=int(MEMBER)), extras={},
        response=SimpleNamespace(send_message=AsyncMock()))


@pytest.mark.parametrize(("kind", "runs"), [(PRIVATE, False), (PUBLIC, True)])
async def test_a_command_in_a_private_thread_gets_no_answer_and_no_record(tmp_path, kind, runs):
    acts = SimpleNamespace(denied=AsyncMock())
    bridge, journal, thread = _world(tmp_path, kind, command_acts=acts)
    interaction = _interaction(thread)
    assert await bridge._slash_admission(interaction) is runs
    acts.denied.assert_not_awaited()
    interaction.response.send_message.assert_not_awaited()
    assert journal.recover() == []


def _rest(calls: list[str]) -> web.Application:
    async def handle(request: web.Request) -> web.Response:
        calls.append(f"{request.method} {request.path}")
        if request.method == "POST":
            return web.json_response({"id": "777000111"})
        return web.Response(status=204)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    return app


def _action(op: str) -> dict[str, Any]:
    return {"action_id": f"a:{op}", "op": op, "request": {
        "target": {"kind": "group", "id": CONV, "thread": THREAD}, "text": "posted",
        "emoji": "\U0001F44D", "to_message_id": TARGET, "message_id": "7"}}


@pytest.mark.parametrize(("kind", "state"), [(PRIVATE, "rejected"), (PUBLIC, "confirmed")])
@pytest.mark.parametrize("op", ["send", "react", "edit", "typing"])
async def test_an_effect_aimed_at_a_private_thread_is_refused_before_any_effect(
        tmp_path, aiohttp_server, op, kind, state):
    calls: list[str] = []
    server = await aiohttp_server(_rest(calls))
    bridge, _, thread = _world(tmp_path, kind, bot_token="b",  # noqa: S106 — fixture secret
                               api_base=str(server.make_url("/api")))
    reply = await DiscordRestActionService(bridge).run(_action(op))
    touched = bool(calls) or thread.typing.await_count or thread.fetch_message.await_count
    assert (reply.state, bool(touched)) == (state, kind == PUBLIC)


async def test_channel_reads_leave_a_private_thread_out(tmp_path, aiohttp_client):
    bridge, _, private = _world(tmp_path, PRIVATE)
    guild = private.guild
    open_thread = FakeDiscordChannel(int(THREAD) + 1, "open", guild, PUBLIC)
    open_thread.parent_id = int(ROOM)
    guild.threads.append(open_thread)
    client = await aiohttp_client(bridge.routes())
    auth = {"Authorization": "Bearer t"}

    async def read(op: str, **params: str) -> Any:
        resp = await client.post("/v1/reads", json={"op": op, "params": params}, headers=auth)
        return (await resp.json())["value"]

    assert (await read("channels", guild_id=GUILD))["threads"] == {str(open_thread.id): ROOM}
    assert await read("channel", channel_id=THREAD) is None
    assert (await read("channel", channel_id=str(open_thread.id)))["parent_id"] == ROOM
    assert (await client.get(f"/v1/channels/{THREAD}", headers=auth)).status == 404


@pytest.mark.parametrize(("kind", "reaches"), [(PRIVATE, False), (PUBLIC, True)])
async def test_direct_mode_drops_a_private_thread_and_sends_nothing_there(
        monkeypatch, aiohttp_server, kind, reaches):
    calls: list[str] = []
    server = await aiohttp_server(_rest(calls))
    guild = FakeDiscordGuild(int(GUILD))
    guild.threads.append(_thread(guild, kind))
    adapter = DiscordAdapter("tok", base_url=str(server.make_url("/api")))
    adapter._own_id = "999"
    adapter._identity = PlatformIdentity(platform="discord", primary="999")
    received: list[Any] = []

    async def _ingest(message: Any) -> None:
        received.append(message)

    async def _listen(self, on_message_cb, on_edit_cb=None, on_touch_cb=None,
                      on_observation_cb=None):
        adapter._current_client = FakeDiscordClient([guild])
        await on_message_cb(_message(guild.threads[0]))
        await on_edit_cb(_message(guild.threads[0], edited=True))
        await on_touch_cb("delete", _raw())
        target = ConversationTarget("discord", CONV, "group", thread=THREAD)
        await adapter.send(target=target, text="posted")
        reacted = await adapter.react(target=target, emoji="\U0001F44D", to_author=MEMBER,
                                      to_timestamp=0, to_message_id=TARGET)
        assert reacted.ok is reaches
        assert await adapter._outside_private_threads(_interaction(guild.threads[0])) is reaches

    monkeypatch.setattr(DiscordListener, "listen", _listen)
    await adapter.listen(on_message=_ingest)
    assert ([m.conversation_id for m in received], [c.split()[0] for c in calls]) == (
        ([CONV] * 3, ["POST", "PUT"]) if reaches else ([], []))


@pytest.mark.parametrize(("kind", "posts"), [(PRIVATE, 0), (PUBLIC, 1)])
async def test_a_music_notice_never_posts_into_a_private_thread(kind, posts):
    guild = FakeDiscordGuild(int(GUILD))
    thread = _thread(guild, kind)
    guild.threads.append(thread)
    client = FakeDiscordClient([guild])
    notify = make_notify(client=lambda: client, guild_id=GUILD, fallback_channel_id=THREAD)
    await notify("now playing")
    assert thread.send.await_count == posts
