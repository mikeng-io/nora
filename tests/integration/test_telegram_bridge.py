"""The telegram bridge against real Nora intake and Postgres, with the Bot API stood in.

Telegram is `nora.testing.telegram_bot_api.FakeBotApi`, a real aiohttp server
answering the Bot API's shapes and refusals, so the bridge runs its real client,
capture, journal, publisher and action service. Faults are real: a refused
connection, a severed answer, a read-only journal. Values are generated."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.app.own_reach import reached_at
from nora.domain.actions import ActionOwner
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import ConversationTarget
from nora.domain.ports import OutboundQuote
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_ACTION, BRIDGE_EVENT, MESSAGES
from nora.obs.metrics import Metrics
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.client import BridgeAdapter, BridgeRoster
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.rehydrate import message_from_dict
from nora.platform.bridge.serving import bridge_services
from nora.platform.registry import AdapterRegistry, AdapterRegistryError
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.platform.telegram.parser import BotSelf, Captured, parse_update
from nora.platform.telegram.roster import TelegramRoster
from nora.testing.telegram_bot_api import FakeBotApi
from nora.web.v1.services import Services, issue_service_credential
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse
from tests.ports import lease_port

pytestmark = pytest.mark.integration

TOKEN = "7000000001:GENERATEDfakeTokenValue_0123456789abc"  # noqa: S105 — generated
SECRET = TOKEN.split(":", 1)[1]
CREDENTIAL, RECOGNISER = issue_service_credential()
INTAKE_CREDENTIAL, INTAKE_RECOGNISER = issue_service_credential()
ACCT = "tg-acct-1"
BOT_ID = 7000000001
GROUP, FORUM, DENIED = -1009000000001, -1009000000005, -1009000000009
SENDER, STRANGER = 5000000101, 5000000303
USER = {"id": SENDER, "is_bot": False, "first_name": "Ash"}
STRANGER_USER = {"id": STRANGER, "is_bot": False, "first_name": "Cy"}
CHATS = {
    GROUP: {"id": GROUP, "type": "supergroup", "title": "Sample room"},
    FORUM: {"id": FORUM, "type": "supergroup", "title": "Forum room", "is_forum": True},
    DENIED: {"id": DENIED, "type": "supergroup", "title": "Not admitted"},
    SENDER: {"id": SENDER, "type": "private", "first_name": "Ash"},
    STRANGER: {"id": STRANGER, "type": "private", "first_name": "Cy"},
}
_ids = iter(range(41, 10_000))


def _message(chat: int, text: str, sender: dict[str, Any] = USER, **extra: Any) -> dict:
    return {"message_id": next(_ids), "date": 1767000000, "chat": CHATS[chat],
            "from": sender, "text": text, **extra}



async def _fast(_seconds: float) -> None:
    await asyncio.sleep(0.01)


def _endpoint(client: TestClient) -> BridgeEndpoint:
    return BridgeEndpoint(str(client.make_url("")).rstrip("/"), CREDENTIAL)


async def _health(client: TestClient) -> dict[str, dict[str, Any]]:
    async with BridgeCalls(_endpoint(client)) as calls:
        return await calls.health()


async def _until(predicate, deadline_s: float = 8.0) -> None:
    end = asyncio.get_running_loop().time() + deadline_s
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition never reached")
        await asyncio.sleep(0.02)  # the journal and the fake are polled state


class World:
    def __init__(self, tmp_path: Path, database_url: str, fake: FakeBotApi,
                 api_url: str, intake_url: str, intake_engine: Any) -> None:
        self.database_url = database_url
        self.fake = fake
        self.api_url = api_url
        self.intake = IntakeSettings(intake_url, INTAKE_CREDENTIAL)
        self.intake_engine = intake_engine
        self.tmp = tmp_path
        self.tasks: list[asyncio.Task] = []
        self.bridges: list[TelegramBridge] = []
        self.clients: list[TestClient] = []
        self.project()

    def project(self, **over: Any) -> None:
        proj = {"revision": 1, "enabled": True, "rooms": [str(GROUP), str(FORUM)],
                "dm_allowed_senders": [str(SENDER)], "receipt_emoji": "👀",
                "room_receipt_senders": {str(GROUP): ["*"]}, **over}
        (self.tmp / "proj").mkdir(exist_ok=True)
        (self.tmp / "proj" / "telegram.json").write_text(json.dumps(proj))

    def cfg(self, journal: str = "journal") -> TelegramBridgeConfig:
        return TelegramBridgeConfig(
            account_key=ACCT, services=bridge_services(RECOGNISER), bot_token=TOKEN,
            api_base=self.api_url,
            port=0, database_url=self.database_url,
            journal_path=self.tmp / journal / "telegram.jsonl",
            projection_dir=self.tmp / "proj", correlation_key=b"generated-correlation-key",
            key_version=1, intake=self.intake)

    def bridge(self, *, token: str = TOKEN, base: str | None = None,
               journal: str = "journal") -> TelegramBridge:
        bridge = TelegramBridge(
            self.cfg(journal), api=BotApi(token, base_url=base or self.api_url),
            store=SqlBridgeStore(create_async_engine(self.database_url)),
            metrics=Metrics(), sleep=_fast)
        self.bridges.append(bridge)
        return bridge

    def run(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task

    async def client(self, bridge: TelegramBridge) -> TestClient:
        client = TestClient(TestServer(bridge.routes()))
        await client.start_server()
        self.clients.append(client)
        return client

    def envelopes_in_journal(self) -> list[dict]:
        path = self.cfg().journal_path
        if not path.exists():
            return []
        from nora.platform.bridge.journal import Journal
        return [r["envelope"] for r in Journal(path).recover() if "envelope" in r]

    async def stream(self) -> list[Envelope]:
        async with self.intake_engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(BRIDGE_EVENT.c.payload)
                .where(BRIDGE_EVENT.c.platform == "telegram",
                       BRIDGE_EVENT.c.account_key == ACCT)
                .order_by(BRIDGE_EVENT.c.seq)
            )).scalars().all()
        return [Envelope.from_fields(row["envelope"]) for row in rows]

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(BaseException):
                await task
        for client in self.clients:
            await client.close()
        for bridge in self.bridges:
            await bridge.close()
            await bridge.store._engine.dispose()
        await self.intake_engine.dispose()


@pytest.fixture
async def world(clean_pg_url, tmp_path, aiohttp_server):
    fake = FakeBotApi(token=TOKEN, bot_id=BOT_ID)
    for chat in CHATS.values():
        fake.add_chat(chat, topics={77} if chat["id"] == FORUM else ())
    fake.opened_private.discard(STRANGER)
    server = await aiohttp_server(fake.app())
    intake_engine = create_async_engine(clean_pg_url)
    intake_store = SqlBridgeStore(intake_engine)
    reg = ServiceRegistration(
        name="telegram-bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.event"}), sources=frozenset({"telegram"}),
        platform_account=f"telegram:{ACCT}")
    door = build_private_door(
        routes=(), metrics=Metrics(), token="",
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=intake_store))),
        services=Services([(reg, INTAKE_RECOGNISER)]))
    intake_server = await aiohttp_server(door)
    w = World(tmp_path, clean_pg_url, fake,
              str(server.make_url("")).rstrip("/"),
              str(intake_server.make_url("")).rstrip("/"),
              intake_engine)
    try:
        yield w
    finally:
        await w.close()


async def _confirmed_past(world: World, update_id: int) -> None:
    await _until(lambda: any(isinstance(o, int) and o > update_id for o in world.fake.offsets))


async def _handed_over(bridge: TelegramBridge) -> None:
    """Until every record the journal holds now was published or skipped."""
    records = len(bridge.journal.recover())
    await _until(lambda: bridge._publisher.offset >= records)


# ---- 1 · inbound and outbound through the contracts ------------------------------------


async def test_admitted_group_and_private_messages_arrive_as_the_shared_typed_message(world):
    text = "😀 你好 @nora_test_bot hi"
    mention = {"type": "mention", "offset": len("😀 你好 ".encode("utf-16-le")) // 2,
               "length": 14}
    group = _message(GROUP, text, entities=[mention])
    private = _message(SENDER, "a private word")
    world.fake.push(message=group)
    last = world.fake.push(message=private)
    bridge = world.bridge()
    world.run(bridge.capture())
    world.run(bridge.publish())
    await _confirmed_past(world, last)
    await _until(lambda: len(world.envelopes_in_journal()) == 2)
    stream = []
    while len(stream) < 2:
        stream = await world.stream()
        await asyncio.sleep(0.02)
    me = BotSelf(BOT_ID, frozenset({"nora_test_bot"}))
    for env, raw in zip(stream, (group, private), strict=True):
        expected = parse_update({"update_id": 1, "message": raw}, me)
        assert isinstance(expected, Captured)
        assert message_from_dict(env.message) == expected.message
    assert [(e.conversation_id, e.conversation_type) for e in stream] == [
        (str(GROUP), "group"), (str(SENDER), "dm")]
    assert message_from_dict(stream[0].message).mentions == {str(BOT_ID)}


async def _pending_row(world: World, conversation_id: str) -> int:
    engine = create_async_engine(world.database_url)
    async with engine.begin() as conn:
        rid = (await conn.execute(sa.insert(MESSAGES).values(
            platform="telegram", conversation_id=conversation_id, conversation_type="group",
            sender_id=str(BOT_ID), ts=1, body="pending", is_nora=1,
            delivery_status="pending", raw_json=json.dumps({"tag_id": "tag-x"}))
            .returning(MESSAGES.c.id))).scalar_one()
    await engine.dispose()
    return int(rid)


async def _adapter(world: World, conversation_id: str) -> BridgeAdapter:
    bridge = world.bridge()
    client = await world.client(bridge)
    rid = await _pending_row(world, conversation_id)
    root = BridgeAdapter("telegram", _endpoint(client))
    return root.bind_owner(ActionOwner(kind="live_invocation", id=str(rid)))


async def test_her_reply_goes_out_quoting_and_stays_in_the_forum_topic(world):
    asked = _message(FORUM, "what time?", message_thread_id=77, is_topic_message=True)
    world.fake.push(message=asked)
    adapter = await _adapter(world, str(FORUM))
    result = await adapter.send(
        target=ConversationTarget("telegram", str(FORUM), "group", thread="77"),
        text="noon", quote=OutboundQuote(ts=1, author_id=str(SENDER),
                                         platform_message_id=str(asked["message_id"])))
    assert result.ok and result.platform_message_ids
    (sent,) = world.fake.sent
    assert sent["params"]["chat_id"] == FORUM
    assert sent["params"]["message_thread_id"] == 77
    assert sent["params"]["reply_parameters"]["message_id"] == asked["message_id"]
    assert result.platform_message_ids == (str(sent["message_id"]),)
    await adapter.close()


async def test_a_rate_limit_reaches_the_app_as_retryable_after_telegrams_wait(world):
    world.fake.refuse_next.append((429, "Too Many Requests: retry after 17", 17))
    adapter = await _adapter(world, str(GROUP))
    result = await adapter.send(target=ConversationTarget("telegram", str(GROUP), "group"),
                                text="hello")
    assert (result.ok, result.retryable, result.retry_after) == (False, True, 17.0)
    assert world.fake.sent == []


async def test_a_reaction_is_unsupported_before_any_telegram_call(world):
    bridge = world.bridge()
    client = await world.client(bridge)
    rid = await _pending_row(world, str(GROUP))
    calls_before = list(world.fake.calls)
    async with BridgeCalls(_endpoint(client)) as calls:
        outcome, _ = await calls.submit({
            "id": "react-1", "kind": "react", "room": str(GROUP), "direct": False,
            "authority": {"kind": "live_invocation", "id": str(rid)}, "emoji": "👍",
            "subject": "41", "account": str(SENDER)})
    assert outcome == "unsupported"
    assert world.fake.calls == calls_before


# ---- 2 · 14 · 13 · denial leaves nothing --------------------------------------------


async def test_a_denied_room_or_sender_leaves_nothing_and_is_still_confirmed(world, caplog):
    caplog.set_level(logging.DEBUG)
    word = "denied-content-marker"
    denied = [
        world.fake.push(message=_message(DENIED, word)),
        world.fake.push(message=_message(STRANGER, word, STRANGER_USER)),
        # Refused on their own fields, though the chat ids are admitted ones.
        world.fake.push(message=_message(SENDER, word, business_connection_id="bc-1")),
        world.fake.push(message=_message(GROUP, word, guest_query_id="gq-1")),
        world.fake.push(message=_message(GROUP, word) | {
            "chat": {**CHATS[GROUP], "is_direct_messages": True}}),
        world.fake.push(channel_post=_message(DENIED, word) | {
            "chat": {"id": DENIED, "type": "channel", "title": "c"}}),
        # Admitted room, but a kind this bridge does not capture: counted, nothing else.
        world.fake.push(message=_message(GROUP, word) | {"text": None, "contact": {
            "phone_number": "+00000000000", "first_name": word}}),
    ]
    admitted = world.fake.push(message=_message(GROUP, "an admitted word"))  # positive control
    bridge = world.bridge()
    world.run(bridge.capture())
    world.run(bridge.publish())
    await _confirmed_past(world, admitted)
    assert max(denied) < admitted
    envelopes = world.envelopes_in_journal()
    assert [json.loads(json.dumps(e))["message"]["body"] for e in envelopes] == [
        "an admitted word"]
    stream: list[Envelope] = []
    while not stream:
        stream = await world.stream()
        await asyncio.sleep(0.02)
    assert [e.message["body"] for e in stream] == ["an admitted word"]
    engine = create_async_engine(world.database_url)
    async with engine.begin() as conn:
        assert (await conn.execute(sa.select(sa.func.count()).select_from(BRIDGE_ACTION))
                ).scalar_one() == 0, "no receipt for anything"
    await engine.dispose()
    assert word not in caplog.text
    metrics = bridge._metrics.render()
    assert 'nora_telegram_updates_total{outcome="denied",reason="admission"} 2.0' in metrics
    assert 'outcome="refused",reason="business"' in metrics
    assert 'outcome="captured",reason=""} 1.0' in metrics
    assert 'outcome="uncaptured",reason="no_content"} 1.0' in metrics


async def test_a_stranger_is_read_for_the_one_command_of_a_first_account_while_somebody_waits(
        world):
    world.project()
    (world.tmp / "proj" / "telegram.first-account.json").write_text(
        json.dumps({"link_until_ms": 4_000_000_000_000, "unlink_senders": []}))
    for said in ("hello", "!!!link me", "!!!unlink", "!!!link"):
        last = world.fake.push(message=_message(STRANGER, said, STRANGER_USER))
    bridge = world.bridge()
    world.run(bridge.capture())
    await _confirmed_past(world, last)
    [taken] = world.envelopes_in_journal()
    assert (taken["message"]["body"], taken["conversation_type"], taken["conversation_id"]) == (
        "!!!link", "dm", str(STRANGER))
    assert not taken.get("receipt")


async def test_an_anonymous_admins_message_names_no_person_even_in_a_person_only_grant(world):
    """The stand-in `from` user carries a person's id here; it must not admit a DM or match."""
    world.project(rooms=[], dm_allowed_senders=[str(SENDER)])
    stand_in = dict(USER)  # Telegram's fake sender, made to collide with a granted person
    msg = _message(GROUP, "posted anonymously", stand_in, sender_chat=CHATS[GROUP])
    uid = world.fake.push(message=msg)
    bridge = world.bridge()
    world.run(bridge.capture())
    await _confirmed_past(world, uid)
    assert world.envelopes_in_journal() == []
    world.project()  # the room admitted: captured, as the chat and never the stand-in
    uid = world.fake.push(message=_message(GROUP, "again", stand_in, sender_chat=CHATS[GROUP]))
    await _confirmed_past(world, uid)
    (env,) = world.envelopes_in_journal()
    assert env["sender_id"] == f"chat:{GROUP}"


# ---- 3 · confirmation follows the journal -----------------------------------------------


async def test_a_journal_that_cannot_append_confirms_nothing_and_reading_goes_on_once_it_can(world):
    bridge = world.bridge()
    world.run(bridge.capture())
    await _until(lambda: bridge.state == "reading")
    world.cfg().journal_path.chmod(0o444)
    uid = world.fake.push(message=_message(GROUP, "cannot be held"))
    await _until(lambda: bridge.state == "journal_broken")
    client = await world.client(bridge)
    capture = (await _health(client))["capture"]
    assert (capture["state"], capture["reason"]) == ("unavailable", "journal_broken")
    assert uid in world.fake.pending_ids, "the update was never confirmed"
    assert all(o is None or o <= uid for o in world.fake.offsets)
    world.cfg().journal_path.chmod(0o644)
    await _confirmed_past(world, uid)
    assert [env["message"]["body"] for env in world.envelopes_in_journal()] == ["cannot be held"]
    assert (await _health(client))["capture"]["state"] == "ok"


async def test_a_lock_that_cannot_be_made_beside_the_journal_is_told(world):
    journal = world.cfg().journal_path
    journal.parent.parent.mkdir(exist_ok=True)
    journal.parent.write_text("in the way")
    bridge = world.bridge()
    world.run(bridge.capture())
    await _until(lambda: bridge.state == "journal_broken")
    parts = await _health(await world.client(bridge))
    assert [parts[name]["reason"] for name in ("session", "capture")] == [
        "starting", "journal_broken"]
    journal.parent.unlink()
    await _until(lambda: bridge.state == "reading")


async def test_a_crash_between_append_and_confirm_redelivers_and_the_key_recognises_it(world):
    uid = world.fake.push(message=_message(GROUP, "said once"))
    first = world.bridge()
    assert await first.identify()
    first.journal.probe()
    (update,) = [u for u in world.fake._pending if u["update_id"] == uid]
    await first.handle(update)  # journaled; the confirming getUpdates never happens
    assert uid in world.fake.pending_ids
    second = world.bridge()
    world.run(second.capture())
    world.run(second.publish())
    await _confirmed_past(world, uid)
    journaled = world.envelopes_in_journal()
    assert len(journaled) == 2 and journaled[0]["source_key"] == journaled[1]["source_key"]
    await _handed_over(second)
    assert [e.message["body"] for e in await world.stream()] == ["said once"]


async def test_what_waited_in_two_chats_is_queued_once_and_in_order_past_a_crash(world):
    waiting = [world.fake.push(message=message) for message in (
        _message(GROUP, "1"), _message(SENDER, "2"), _message(GROUP, "3"), _message(SENDER, "4"))]
    first = world.bridge()
    assert await first.identify()
    first.journal.probe()
    for update in list(world.fake._pending)[:2]:
        await first.handle(update)  # two journaled, none confirmed when it dies
    second = world.bridge()
    world.run(second.capture())
    world.run(second.publish())
    await _confirmed_past(world, waiting[-1])
    await _handed_over(second)
    assert [e.message["body"] for e in await world.stream()] == ["1", "2", "3", "4"]


@pytest.mark.parametrize("damage", ["missing", "unreadable", "withheld"])
async def test_an_unreadable_admission_file_holds_the_update_and_never_refuses_it(world, damage):
    artifact = world.tmp / "proj" / "telegram.json"
    if damage == "missing":
        artifact.unlink()
    elif damage == "withheld":
        world.project(enabled=False, rooms=[], access_unknown="settings_unloaded")
    else:
        artifact.write_text('{"revision": 1, "enab')
    uid = world.fake.push(message=_message(GROUP, "sent before admission was known"))
    bridge = world.bridge()
    world.run(bridge.capture())
    await _until(lambda: bridge.state == "admission_unavailable")
    assert uid in world.fake.pending_ids, "the update was never confirmed"
    assert world.envelopes_in_journal() == []
    world.project()  # the publisher writes it: the held update is admitted, not lost
    await _confirmed_past(world, uid)
    assert bridge.state == "reading"
    assert [e["message"]["body"] for e in world.envelopes_in_journal()] == [
        "sent before admission was known"]


async def test_an_update_numbered_lower_after_a_quiet_week_is_still_captured(world, monkeypatch):
    """Telegram picks the next update id at random after a week without updates."""
    monkeypatch.setattr("nora.platform.telegram.bridge.LONG_POLL_SECONDS", 0.05)
    before = world.fake.push(message=_message(GROUP, "before the quiet week"))
    bridge = world.bridge()
    world.run(bridge.capture())
    await _confirmed_past(world, before)
    await _until(lambda: world.fake.offsets[-1] is None)  # an empty answer: all confirmed
    world.fake._next_update = 5
    after = world.fake.push(message=_message(GROUP, "after the quiet week"))
    await _until(lambda: after + 1 in world.fake.offsets)
    assert [e["message"]["body"] for e in world.envelopes_in_journal()] == [
        "before the quiet week", "after the quiet week"]


# ---- 4 · restarts -------------------------------------------------------------------------


async def test_admitted_messages_survive_a_bridge_restart_and_an_app_restart(world):
    uid = world.fake.push(message=_message(GROUP, "kept across restarts"))
    first = world.bridge()
    task = world.run(first.capture())  # no publisher: the bridge stops before it hands over
    await _confirmed_past(world, uid)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await first.close()
    assert await world.stream() == []
    second = world.bridge()  # bridge restart: the journal is replayed into Nora's intake
    world.run(second.publish())
    await _handed_over(second)
    # App restart: a fresh SqlBridgeStore sees the durable event and claimable ingest work.
    store = SqlBridgeStore(create_async_engine(world.database_url))
    try:
        async with store._engine.begin() as conn:
            count = (await conn.execute(sa.select(sa.func.count()).select_from(BRIDGE_EVENT)
                                        .where(BRIDGE_EVENT.c.platform == "telegram"))
                     ).scalar_one()
        assert count == 1
        claimed = await store.claim_next(owner="app-after-restart", lease_seconds=60)
        assert claimed is not None and claimed.platform == "telegram" and claimed.kind == "ingest"
    finally:
        await store._engine.dispose()


async def test_a_groups_title_is_read_and_its_members_never_are(world):
    client = await world.client(world.bridge())
    roster = TelegramRoster(BridgeRoster("telegram", _endpoint(client)))
    told = await roster.roster(conversation_id=str(GROUP))
    assert (told.available, told.members, told.room_name) == (False, (), "Sample room")
    unknown = await roster.roster(conversation_id="-1009000000404")
    assert (unknown.available, unknown.room_name) == (False, "")


# ---- 10 · token, reachability, second readers ------------------------------------------


async def test_a_refused_token_is_misconfiguration_the_app_refuses_to_start_with(world):
    bridge = world.bridge(token="7000000001:GENERATEDwrongTokenValue_000000000000")  # noqa: S106
    await bridge.capture()
    assert bridge.state == "token_refused"
    assert "getUpdates" not in world.fake.calls
    client = await world.client(bridge)
    with pytest.raises(AdapterRegistryError, match="refused"):
        await _registry(client)


async def test_a_bot_whose_token_is_taken_back_has_no_account_any_more(world):
    bridge = world.bridge()
    client = await world.client(bridge)
    world.fake.refuse_next.append((401, "Unauthorized", None))
    await bridge.capture()  # it learns who it is, and is refused at its first reading
    assert (bridge.state, bridge.me is None) == ("token_refused", False)
    async with BridgeCalls(_endpoint(client)) as calls:
        with pytest.raises(BridgeUnavailableError, match="own-accounts -> 503"):
            await calls.own_accounts()


async def _registry(client: TestClient) -> AdapterRegistry:
    """Nora at her start, whose wait for this bridge is over at once."""
    ticks = iter(range(0, 10_000, 30))
    return await AdapterRegistry.from_config(
        SimpleNamespace(telegram=SimpleNamespace(
            enabled=True, mode="bridge", base_url=str(client.make_url("")).rstrip("/"))),
        metrics=Metrics(), bridge_credentials={"telegram": CREDENTIAL}, sleep=_fast,
        clock=lambda: float(next(ticks)))


async def test_nora_tells_where_to_write_to_her_by_what_her_bot_is_called_now(world):
    bridge = world.bridge()
    world.run(bridge.capture())
    await _until(lambda: bridge.state == "reading")
    registry = await _registry(await world.client(bridge))
    await registry.recover("telegram", sleep=_fast)
    assert await reached_at(registry) == {"telegram": "nora_test_bot"}
    bridge.state = "token_refused"
    assert await reached_at(registry) == {"telegram": None}, "whose bot it was is told as hers"
    await registry.adapters["telegram"].close()


async def test_an_unreachable_telegram_degrades_this_platform_only(world):
    bridge = world.bridge(base=f"http://127.0.0.1:{lease_port()}")
    world.run(bridge.capture())
    await _until(lambda: bridge.state == "unreachable")
    client = await world.client(bridge)
    async with BridgeCalls(_endpoint(client)) as calls:
        with pytest.raises(BridgeUnavailableError) as unknown:
            await calls.own_accounts()
    assert unknown.value.status == 503
    registry = await _registry(client)
    assert registry.state_of("telegram") == "degraded"
    await registry.adapters["telegram"].close()


@pytest.mark.parametrize("holder", ["webhook", "second_reader"])
async def test_a_webhook_or_a_second_reader_stops_capture_and_is_reported(world, holder):
    bridge = world.bridge()
    if holder == "webhook":
        world.fake.webhook_url = "https://hooks.example.invalid/bot"
        await bridge.capture()
    else:
        task = world.run(bridge.capture())
        await _until(lambda: bridge.state == "reading" and world.fake._open_poll is not None)
        other = BotApi(TOKEN, base_url=world.api_url)  # another installation's reader
        other_poll = asyncio.ensure_future(other.call("getUpdates", {"timeout": 1}))
        await _until(lambda: task.done())
        with contextlib.suppress(Exception):
            await other_poll
        await other.close()
    assert (bridge.state, bridge.conflict) == ("conflict", holder)
    client = await world.client(bridge)
    capture = (await _health(client))["capture"]
    assert (capture["state"], capture["reason"]) == ("unavailable", holder)
    assert not {"deleteWebhook", "setWebhook", "logOut", "close"} & set(world.fake.calls)


async def test_two_copies_never_read_together_even_while_one_replaces_the_other(world):
    old = world.bridge()
    old_task = world.run(old.capture())
    await _until(lambda: old.state == "reading")
    new = world.bridge()
    new_task = world.run(new.capture())
    world.run(new.publish())
    await _until(lambda: new.state == "standby")
    polls = world.fake.calls.count("getUpdates")
    await _until(lambda: world.fake.calls.count("getUpdates") >= polls)  # time passes
    for _ in range(20):
        await asyncio.sleep(0.01)
        assert new.state == "standby" and old.state == "reading"
        assert new._publisher.offset == 0, "a waiting copy never replays the shared journal"
    old_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await old_task
    await old.close()
    await _until(lambda: new.state == "reading" and new._publisher.offset > 0)
    uid = world.fake.push(message=_message(GROUP, "after the handover"))
    await _confirmed_past(world, uid)
    assert old.state == "reading" and old_task.done(), "the old copy stopped, never conflicted"
    assert new.state == "reading" and not new_task.done()


# ---- 9 · the token stays out of every surface -----------------------------------------


async def test_the_bot_token_reaches_no_log_span_metric_or_answer(world, caplog,
                                                                    exported_spans):
    caplog.set_level(logging.DEBUG)
    broken = world.bridge(base=f"http://127.0.0.1:{lease_port()}", journal="elsewhere")
    world.run(broken.capture())
    await _until(lambda: broken.state == "unreachable")
    working = world.bridge()
    world.run(working.capture())
    world.run(working.publish())
    uid = world.fake.push(message=_message(GROUP, "traced"))
    await _confirmed_past(world, uid)
    world.fake.drop_next_send = 1
    adapter = await _adapter(world, str(GROUP))
    sent = await adapter.send(target=ConversationTarget("telegram", str(GROUP), "group"),
                              text="lost answer")
    assert sent.uncertain
    answers = []
    for bridge in (broken, working):
        client = await world.client(bridge)
        for path in ("/v1/system/health", "/v1/platform/own-accounts", "/metrics"):
            resp = await client.get(path, headers={"Authorization": f"Bearer {CREDENTIAL}"})
            answers.append(await resp.text())
    spans = exported_spans.get_finished_spans()
    assert spans, "positive control: the capture and the send were traced"
    surfaces = "\n".join([
        *answers, *(json.dumps(dict(s.attributes or {}), default=str) for s in spans),
        *(s.name for s in spans),
        *(r.getMessage() for r in caplog.records
          if not r.name.startswith(("aiohttp.access", "aiohttp.server")))])
    assert SECRET not in surfaces
    await adapter.close()
