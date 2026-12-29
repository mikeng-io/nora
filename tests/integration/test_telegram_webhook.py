"""Telegram calls Nora: an update posted as Telegram posts it, over real Postgres, with a stand-in
for the Bot API and a model that says a set reply. Every id, name and token is generated."""

from __future__ import annotations

import asyncio
import signal
import socket
import subprocess
import sys
import time
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa

from nora.app import telegram_inside
from nora.app.startup import StartupError
from nora.app.telegram_inside import TelegramInside
from nora.app.telegram_receiver import TelegramReceiver
from nora.config import load
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.platform.telegram.webhook import SECRET_HEADER
from nora.testing.telegram_bot_api import FakeBotApi
from tests.integration.test_work_door import make as make
from tests.integration.test_work_door_kinds import model as model
from tests.integration.work_door_world import (
    ACCOUNT,
    KEY,
    ROOM,
    SENDER,
    World,
    open_connections,
    states,
)

pytestmark = pytest.mark.integration

SECRET = "generated_webhook-secret"  # noqa: S105 — generated
CHAT = {"id": int(ROOM), "type": "supergroup", "title": "Family"}


def update(number: int, text: str, *, chat: dict[str, Any] = CHAT) -> dict[str, Any]:
    """One update with the fields that the Bot API sends for a member's message in a group."""
    entities = [{"offset": 0, "length": len("@nora_test_bot"), "type": "mention"}]
    return {"update_id": 900000000 + number, "message": {
        "message_id": number, "date": int(time.time()), "chat": chat, "text": text,
        "from": {"id": int(SENDER), "is_bot": False, "first_name": "Ash", "language_code": "en"},
        **({"entities": entities} if text.startswith("@nora_test_bot") else {})}}


@pytest.fixture
async def telegram(aiohttp_server):
    served = FakeBotApi(token="7000000001:GENERATED")  # noqa: S106 — generated
    served.add_chat(CHAT)
    served.url = str((await aiohttp_server(served.app())).make_url("")).rstrip("/")
    return served


@pytest.fixture
def called(make, model, monkeypatch, unused_tcp_port, telegram):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", telegram.token)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("NORA_BRIDGE_CORRELATION_KEY", "ab" * 32)
    return make(llm={"base_url": model.url}, platforms={"telegram": {
        "enabled": True, "webhook": True, "account_key": ACCOUNT,
        "base_url": f"http://127.0.0.1:{unused_tcp_port}"}})


async def _post(port: int, sent: dict[str, Any], secret: str | None = SECRET) -> int:
    headers = {} if secret is None else {SECRET_HEADER: secret}
    async with aiohttp.ClientSession() as http, http.post(
            f"http://127.0.0.1:{port}/telegram", json=sent, headers=headers) as resp:
        assert await resp.read() == b""
        return resp.status


class _Queue(list):
    def send(self, *nudge: Any) -> None:
        self.append(nudge)


def _said(telegram: FakeBotApi) -> list[tuple[int, str]]:
    return [(sent["params"]["chat_id"], sent["params"]["text"]) for sent in telegram.sent]


async def test_taking_an_update_leaves_no_connection_open(called, telegram):
    text = called.config.read_text()
    called.config.write_text(text.replace("[store]\n", "[store]\nkeep_connections = false\n"))
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        engine, opened = door.deps.bridge_runtime.store._engine, []
        sa.event.listen(engine.sync_engine, "connect", lambda conn, _: opened.append(conn))
        assert await _post(inside.port, update(41, "@nora_test_bot are you coming?")) == 200
        assert len(opened) == 1
        assert await open_connections(called) == 0


async def test_a_message_to_nora_is_answered_once_and_the_same_update_again_does_nothing(
    called, telegram,
):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        said = update(41, "@nora_test_bot are you coming on Sunday?")
        for _ in range(2):
            assert await _post(inside.port, said) == 200
            assert await door.work("room", KEY) == {"state": "done"}
            assert _said(telegram) == [(int(ROOM), "generated reply")]
    assert "getUpdates" not in telegram.calls


@pytest.mark.parametrize("secret", [None, "", "generated_webhook-secreT", "ünknown"])
async def test_without_the_right_secret_nothing_is_recorded_and_nothing_is_said(
    called, telegram, secret,
):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        assert await _post(inside.port, update(41, "@nora_test_bot hello"), secret) == 401
        assert await door.work("room", KEY) == {"state": "done"}
        assert await states(door.deps.bridge_runtime.store) == []
        assert telegram.sent == []


async def test_a_secret_that_is_no_text_is_a_wrong_one(called, telegram):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside):
        reader, writer = await asyncio.open_connection("127.0.0.1", inside.port)
        writer.write(b"POST /telegram HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n"
                     + SECRET_HEADER.encode() + b": \xff\r\n\r\n")
        assert (await reader.readline()).split()[1] == b"401"
        writer.close()


async def test_a_message_that_does_not_call_her_is_recorded_and_not_answered(called, telegram):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        store = door.deps.bridge_runtime.store
        assert await _post(inside.port, update(41, "see you all on Sunday")) == 200
        assert await door.work("room", KEY) == {"state": "done"}
        async with store._engine.connect() as conn:
            assert (await conn.scalars(sa.text("SELECT body FROM messages"))).all() == [
                "see you all on Sunday"]
        assert telegram.sent == []


async def test_a_room_policy_does_not_name_leaves_nothing(called, telegram):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        elsewhere = {"id": -1009000000002, "type": "supergroup", "title": "Elsewhere"}
        sent = update(41, "@nora_test_bot hello", chat=elsewhere)
        assert await _post(inside.port, sent) == 200
        assert await states(door.deps.bridge_runtime.store) == []


async def test_the_receiver_records_an_update_and_the_main_process_answers_it(called, telegram):
    """Each is a process of its own on AWS: the first never answers, the second never receives."""
    text = called.config.read_text()
    called.config.write_text(text.replace("[store]\n", "[store]\nkeep_connections = false\n"))
    sent, inside = _Queue(), TelegramInside(api_base=telegram.url, port=0)
    receiver = TelegramReceiver(load(called.config), nudges=sent, telegram=inside)
    try:
        await receiver.start()
        assert await _post(inside.port, update(41, "@nora_test_bot hello"), secret=None) == 401
        assert sent == []
        for _ in range(2):  # Telegram may say it twice
            assert await _post(inside.port, update(41, "@nora_test_bot hello")) == 200
        # Work still owed is asked for again; a nudge too many finds nothing.
        assert set(sent) == {(WorkKind.ROOM, KEY, None)}
        assert await states(SqlBridgeStore(inside.engine)) == [("ingest", "pending")]
        assert _said(telegram) == []
        assert await open_connections(called) == 0
    finally:
        await receiver.shutdown()
    async with called.door(telegram=TelegramInside(api_base=telegram.url, port=0)) as door:
        assert await door.work("room", KEY) == {"state": "done"}
        assert _said(telegram) == [(int(ROOM), "generated reply")]


async def test_the_receiver_refuses_to_start_where_nothing_would_answer(called):
    with pytest.raises(StartupError, match=r"\[work_queue\] queue is unset"):
        TelegramReceiver(load(called.config))


@pytest.mark.parametrize("off", ["enabled", "webhook"])
async def test_the_receiver_refuses_to_start_where_telegram_does_not_call(make, off):
    config = make(platforms={"telegram": {"enabled": True, "webhook": True, off: False}}).config
    with pytest.raises(StartupError, match="enabled and webhook must both be true"):
        TelegramReceiver(load(config))


async def test_the_receiver_refuses_to_start_with_a_token_telegram_refuses(called, telegram):
    telegram.token = "7000000001:ANOTHER"  # noqa: S105 — generated
    receiver = TelegramReceiver(load(called.config), nudges=_Queue(), telegram=TelegramInside(
        api_base=telegram.url, port=0))
    try:
        with pytest.raises(StartupError, match="refused the bot token"):
            await receiver.start()
    finally:
        await receiver.shutdown()


async def test_a_call_waits_for_telegram_to_say_who_the_bot_is(called, telegram, monkeypatch):
    """A function is frozen between two calls, so what a start did not hear, a call must."""
    who, may_say = telegram._m_getMe, asyncio.Event()

    async def late(params: dict[str, Any]) -> Any:
        await may_say.wait()
        return await who(params)

    monkeypatch.setattr(telegram, "_m_getMe", late)
    inside = TelegramInside(api_base=telegram.url, port=0)
    receiver = TelegramReceiver(load(called.config), nudges=_Queue(), telegram=inside)
    try:
        with monkeypatch.context() as patch:
            patch.setattr("nora.app.telegram_inside.IDENTITY_SECONDS", 0.01)
            await receiver.start()
            assert await _post(inside.port, update(41, "@nora_test_bot hello")) == 503
        posted = asyncio.ensure_future(_post(inside.port, update(41, "@nora_test_bot hello")))
        asyncio.get_running_loop().call_later(0.1, may_say.set)
        assert await posted == 200
    finally:
        await receiver.shutdown()


@pytest.mark.parametrize(("away", "recorded"), [
    ("refuses the token", "signed_out"), ("refuses the call", "down"), ("never answers", "down")])
async def test_a_sweep_records_whether_telegram_is_there_now(
    called, telegram, monkeypatch, away, recorded,
):
    """No loop runs here, and the status page tells of Telegram by this record alone."""
    token = telegram.token
    async with called.door(telegram=TelegramInside(api_base=telegram.url, port=0)) as door:
        async def swept() -> list[str]:
            door.process._read_at = 0.0  # a minute later
            assert (await door.ask({"kind": "sweep"}))[0] == 200
            async with door.deps.bridge_runtime.store._engine.connect() as conn:
                return list(await conn.scalars(sa.select(SOURCE_HEALTH.c.outcome).where(
                    SOURCE_HEALTH.c.source == "telegram").order_by(SOURCE_HEALTH.c.id)))

        assert await swept() == ["up"]
        api = door.process._telegram._bridge.api
        with (socket.create_server(("127.0.0.1", 0)) as silent,
              monkeypatch.context() as patch):
            if away == "refuses the token":
                telegram.token = "another"  # noqa: S105 — so the bot's own is refused
            else:
                port = silent.getsockname()[1] if away == "never answers" else 9
                api._base_url = f"http://127.0.0.1:{port}"
                patch.setattr(telegram_inside, "IDENTITY_SECONDS", 1.0)  # no answer comes
            assert await swept() == ["up", recorded]
        telegram.token, api._base_url = token, telegram.url
        assert (await swept())[-1] == "up"


async def test_the_receivers_command_reports_errors_and_ends_when_it_cannot_start(
    make, monkeypatch, telegram,
):
    """An installer who asked for error reports gets them from here too: a message that cannot be
    recorded is told nowhere else."""
    monkeypatch.setenv("GENERATED_DSN", "http://generated@127.0.0.1:1/1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", telegram.token)
    monkeypatch.setenv("NORA_BRIDGE_CORRELATION_KEY", "ab" * 32)
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    world = make(
        work_queue={"queue": f"arn:aws:sqs:ap-southeast-1:{'0' * 12}:made-up.fifo",
                    "schedule_role": f"arn:aws:iam::{'0' * 12}:role/made-up"},
        obs={"errors": {"enabled": True, "dsn_env": "GENERATED_DSN"}},
        platforms={"telegram": {"enabled": True, "webhook": True, "account_key": ACCOUNT,
                                "base_url": "http://127.0.0.1:18094"}})
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora.app.telegram_receiver", "--config", str(world.config),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    async with asyncio.timeout(40):
        said = (await process.communicate())[0].decode()
    assert process.returncode == 1 and "webhook needs TELEGRAM_WEBHOOK_SECRET" in said, said
    assert "sentry: error reporting on" in said


def test_the_receiver_loads_no_agent_model_or_other_platform():
    """Its start is what a quiet room's first message waits for."""
    said = subprocess.run(
        [sys.executable, "-c", "import sys, nora.app.telegram_receiver; print(*sys.modules)"],
        capture_output=True, text=True, check=True).stdout.split()
    assert "nora.app.telegram_receiver" in said
    assert {"strands", "openai", "mcp", "discord", "nora.app.composition"} & set(said) == set()


async def test_a_room_taken_out_of_policy_is_refused_from_the_next_update_on(called, telegram):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        store, policy = door.deps.bridge_runtime.store, called.config.with_name("policy.toml")
        assert await _post(inside.port, update(41, "see you all on Sunday")) == 200
        recorded = await states(store)
        policy.write_text(policy.read_text().replace(ROOM, "-1009000000003"))
        assert await _post(inside.port, update(42, "or on Monday")) == 200
        assert len(recorded) == 1 and await states(store) == recorded


async def test_an_update_that_could_not_be_recorded_is_asked_for_again(
    called, telegram, monkeypatch,
):
    inside = TelegramInside(api_base=telegram.url, port=0)
    async with called.door(telegram=inside) as door:
        store = door.deps.bridge_runtime.store
        async with store._engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE bridge_event RENAME TO away"))
        assert await _post(inside.port, update(41, "@nora_test_bot hello")) == 503
        async with store._engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE away RENAME TO bridge_event"))
        assert await _post(inside.port, update(41, "@nora_test_bot hello")) == 200
        assert len(await states(store)) == 1


@pytest.mark.parametrize(("change", "said"), [
    ({"base_url": "http://telegram-bridge:18094"}, "base_url"),
    ({"webhook_secret_env": "GENERATED_AND_UNSET"}, "GENERATED_AND_UNSET")])
async def test_a_setting_it_cannot_work_with_stops_the_start(called, make, change, said):
    config = {"enabled": True, "webhook": True, "account_key": ACCOUNT,
              "base_url": "http://127.0.0.1:18094", **change}
    with pytest.raises(StartupError, match=said):
        async with make(platforms={"telegram": config}).door():
            pass


_SERVE = """
import asyncio, sys
from pathlib import Path
from nora.__main__ import work_door_process
from nora.app.telegram_inside import TelegramInside

async def main():
    config, api, port = sys.argv[1:]
    process = await work_door_process(Path(config), port=0, private_port=0,
                                      telegram=TelegramInside(api_base=api, port=int(port)))
    await process.run()

asyncio.run(main())
"""


async def _killed_before_it_recorded(
    world: World, api: str, port: int, store: SqlBridgeStore, sent: dict[str, Any],
) -> None:
    """Post to a process of its own and kill it while the database holds back its record."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _SERVE, str(world.config), api, str(port),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(40), store._engine.connect() as held:
            async with aiohttp.ClientSession() as http:
                while True:
                    try:
                        async with http.get(f"http://127.0.0.1:{port}/live"):
                            break
                    except aiohttp.ClientError:
                        assert process.returncode is None
                        await asyncio.sleep(0.05)  # another process's start is polled state
            await held.execute(sa.text("LOCK TABLE bridge_event IN EXCLUSIVE MODE"))
            posted = asyncio.ensure_future(_post(port, sent))
            waits = sa.text(
                "SELECT count(*) FROM pg_locks JOIN pg_database d ON d.oid = database"
                " WHERE NOT granted AND datname = current_database()")
            while not await held.scalar(waits):
                assert not posted.done()
                await asyncio.sleep(0.05)  # what another process waits for is polled state
            process.send_signal(signal.SIGKILL)
            with pytest.raises(aiohttp.ClientError):
                await posted
            await held.rollback()
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


async def test_an_update_whose_process_was_killed_comes_in_with_telegrams_next_try(
    called, telegram, unused_tcp_port_factory, clean_pg_url,
):
    store = SqlBridgeStore(create_sql_engine(clean_pg_url))
    said = update(41, "@nora_test_bot are you coming on Sunday?")
    try:
        await _killed_before_it_recorded(
            called, telegram.url, unused_tcp_port_factory(), store, said)
        assert await states(store) == []
        inside = TelegramInside(api_base=telegram.url, port=0)
        async with called.door(telegram=inside) as door:
            assert await _post(inside.port, said) == 200
            assert await door.work("room", KEY) == {"state": "done"}
        assert _said(telegram) == [(int(ROOM), "generated reply")]
    finally:
        await store._engine.dispose()
