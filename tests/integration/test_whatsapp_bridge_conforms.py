"""The WhatsApp bridge, a Node process run from its own entry point, held to the suite every server
of Nora's API is held to, over a real Postgres and private `intake` door. Only WhatsApp's socket is
a stand-in."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web

from nora.app.api import build_private_door, private_operations
from nora.app.relink import Relinking
from nora.domain.actions import ActionOwner
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import ConversationTarget
from nora.domain.ports import OutboundAttachment, OutboundQuote
from nora.domain.self_presence import transport_state
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.connections import ConnectionDesk, SqlConnections
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.relinks import SqlRelinks
from nora.infra.sql.schema import BRIDGE_EVENT, MESSAGES
from nora.obs.metrics import Metrics
from nora.platform.bridge.calls import (
    BridgeEndpoint,
    BridgeNotSetUpError,
    BridgeUnavailableError,
)
from nora.platform.bridge.client import BridgeAdapter, BridgeRoster
from nora.web.v1.services import Services, issue_service_credential
from tests.infra.test_relink_door import Browser
from tests.ports import lease_port
from tests.web.examine_server import run as examine_server

BRIDGE = Path(__file__).resolve().parents[2] / "deploy/whatsapp-bridge"
ROOM = "120363000000000001@g.us"
TARGET = ConversationTarget("whatsapp", ROOM, "group")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(bool(os.environ.get("CI")) and not os.environ.get("NORA_TEST_WHATSAPP"),
                       reason="the `whatsapp-bridge` job runs it, where its packages are"),
    pytest.mark.skipif(
        shutil.which("node") is None or not (BRIDGE / "node_modules").is_dir(),
        reason="needs node and `npm ci --prefix deploy/whatsapp-bridge`"),
]

GOOD, _GOOD = issue_service_credential()
OTHER, _OTHER = issue_service_credential()
NARROW, _NARROW = issue_service_credential()
INTAKE_CREDENTIAL, _INTAKE_RECOGNISER = issue_service_credential()
_INTAKE_BRIDGE = ServiceRegistration(
    name="whatsapp-bridge", contracts=frozenset({ContractName.INTAKE}),
    kinds=frozenset({"intake.event"}), sources=frozenset({"whatsapp"}),
    platform_account="whatsapp:acct-1")

#: What the suite cannot see of this bridge, so that a new gap is not taken for one of these.
UNCHECKED = {
    # The account has to be signed out for it, and then the bridge does nothing else.
    "POST /v1/platform/operations relink: no sample of the operation",
}



async def _pending_line(database_url: str) -> str:
    engine = create_sql_engine(database_url)
    async with engine.begin() as conn:
        line = (await conn.execute(sa.insert(MESSAGES).values(
            platform="whatsapp", conversation_id=ROOM, conversation_type="group", sender_id="nora",
            ts=1, body="pending", is_nora=1, delivery_status="pending",
            raw_json=json.dumps({"tag_id": uuid4().hex})).returning(MESSAGES.c.id))).scalar_one()
    await engine.dispose()
    return str(line)


class Running:
    """The bridge and what stands in for WhatsApp's servers."""

    def __init__(self, control: str, address: str, line: str, engine: Any) -> None:
        self.control, self.address, self.line, self._engine = control, address, line, engine

    async def ask(self, method: str, path: str, **told: Any) -> Any:
        async with aiohttp.ClientSession() as session, session.request(
                method, self.control + path, json=told or None) as answer:
            return await answer.json(content_type=None)

    @asynccontextmanager
    async def nora(self) -> AsyncIterator[BridgeAdapter]:
        """Nora's own client, for the line she wrote down. A new one names its acts as the last
        did, as her work does when it is taken up again."""
        root = BridgeAdapter("whatsapp", BridgeEndpoint(self.address, GOOD))
        try:
            yield root.bind_owner(ActionOwner("live_invocation", self.line))
        finally:
            await root.close()

    async def sent(self) -> list[str]:
        return [one["what"] for one in await self.ask("GET", "/sent")]

    async def received(self) -> list[dict[str, Any]]:
        """Every event this bridge handed over through `intake`, in order of arrival."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(BRIDGE_EVENT.c.payload)
                .where(BRIDGE_EVENT.c.platform == "whatsapp",
                       BRIDGE_EVENT.c.account_key == "acct-1")
                .order_by(BRIDGE_EVENT.c.seq)
            )).scalars().all()
        return list(rows)


@asynccontextmanager
async def _running(
    database_url: str, kept: Path, **settings: str,
) -> AsyncIterator[Running]:
    (kept / "whatsapp.json").write_text(json.dumps({
        "revision": 1, "generated_ms": 1, "enabled": True, "account_key": "acct-1",
        "rooms": [ROOM], "dm_allowed_senders": [], "self_aliases": [],
        "deterministic_triggers": [], "receipt_emoji": None, "room_receipt_senders": {}}))
    line = await _pending_line(database_url)
    engine = create_sql_engine(database_url)
    store = SqlBridgeStore(engine)
    door = build_private_door(
        routes=(), metrics=Metrics(), token="",
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=store))),
        services=Services([(_INTAKE_BRIDGE, _INTAKE_RECOGNISER)]))
    intake_runner = web.AppRunner(door, access_log=None, shutdown_timeout=0.05)
    await intake_runner.setup()
    await web.TCPSite(intake_runner, "127.0.0.1", 0, reuse_address=True).start()
    intake_url = "http://{}:{}".format(*intake_runner.addresses[0])
    process = await asyncio.create_subprocess_exec(
        "node", "testing/control.mjs", cwd=BRIDGE, stdout=asyncio.subprocess.PIPE,
        env={"PATH": os.environ["PATH"], "HOME": str(kept), "STAND_IN_KEPT": str(kept),
             "STAND_IN_OTHER_RECOGNISER": _OTHER, "NORA_BRIDGE_PORT": str(lease_port()),
             "NORA_BRIDGE_RECOGNISER": _GOOD, "NORA_BRIDGE_PROJECTION_RECOGNISER": _NARROW,
             "NORA_BRIDGE_ACCOUNT_KEY": "acct-1", "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
             "NORA_BRIDGE_JOURNAL": str(kept / "journal.jsonl"),
             "NORA_BRIDGE_INTAKE_URL": intake_url,
             "NORA_BRIDGE_INTAKE_CREDENTIAL": INTAKE_CREDENTIAL,
             "NORA_BRIDGE_PROJECTION_DIR": str(kept), "DATABASE_URL": database_url, **settings})
    out = process.stdout
    assert out is not None
    lines: list[str] = []
    draining: asyncio.Task[None] | None = None
    try:
        async with asyncio.timeout(30):
            while not (said := (await out.readline()).decode()).startswith('{"control"'):
                assert said, f"it ended: {''.join(lines)}"
                lines.append(said)
        told = json.loads(said)

        async def _drain() -> None:
            while said := await out.readline():
                lines.append(said.decode())

        draining = asyncio.create_task(_drain())
        yield Running(told["control"], told["address"], line, engine)
    finally:
        process.terminate()
        await process.wait()
        await intake_runner.cleanup()
        await engine.dispose()
    if draining is not None:
        await draining
    assert not [one for one in lines if "8529000" in one or "Sample" in one or "hello" in one]


def _samples(line: str) -> dict[str, Any]:
    common = {"authority": {"kind": "live_invocation", "id": line}, "direct": False}
    of_message = {**common, "room": ROOM, "subject": "3EB0AAAA", "account": "+85290000002",
                  "sent_at": "2026-12-25T00:00:00.123+00:00"}
    in_room = {**common, "subject": ROOM}
    bodies = {
        "send": ({**in_room, "text": "hello"}, {"text": "goodbye"}),
        "edit": ({**of_message, "text": "hello"}, {"text": "goodbye"}),
        "react": ({**of_message, "emoji": "👍"}, {"emoji": "🎉"}),
        "withdraw": (of_message, {"subject": "3EB0BBBB"}),
        "poll": ({**in_room, "question": "Which?", "options": ["one", "two"]},
                 {"question": "Who?"}),
        "vote": ({**common, "room": ROOM, "subject": "poll:1", "options": ["1"]},
                 {"options": ["0"]}),
        "show_typing": (in_room, {"thread": "7"}),
        "operate": ({"authority": common["authority"], "subject": ROOM, "call": "rename"},
                    {"call": "close"}),
    }
    return {
        "operations": {f"platform.{kind}": {"body": {"kind": kind, **body}, "change": change}
                       for kind, (body, change) in bodies.items()},
        "queries": {"platform.rooms": {"room": ROOM}, "platform.members": {"room": ROOM},
                    "platform.activity": {"kind": "online", "people": ["+85290000002"]}},
        "files": {"platform": {"key": "a1b2", "text": "the bytes of a picture"}},
    }


async def test_the_whatsapp_bridge_keeps_every_rule_of_the_one_api(
    clean_pg_url: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "attachments").mkdir()
    (tmp_path / "attachments/a1b2").write_bytes(b"the bytes of a picture")
    async with _running(clean_pg_url, tmp_path) as bridge:
        samples = tmp_path / "samples.json"
        samples.write_text(json.dumps(_samples(bridge.line)))
        broken = await examine_server({
            "NORA_API_SERVER": "whatsapp-bridge", "NORA_API_ADDRESS": bridge.address,
            "NORA_API_CREDENTIAL": GOOD, "NORA_API_OTHER_CREDENTIAL": OTHER,
            "NORA_API_NARROW_CREDENTIAL": NARROW,
            "NORA_API_NARROW_READS": "platform.own-accounts,platform.rooms",
            "NORA_API_SAMPLES": str(samples), "NORA_API_CONTROL": bridge.control})

    said = capsys.readouterr().out
    assert broken == 0, said
    assert {one.removeprefix("not checked: ") for one in said.splitlines()
            if one.startswith("not checked")} == UNCHECKED


async def _until(so: Callable[[], Awaitable[object]], seconds: float = 15) -> None:
    async with asyncio.timeout(seconds):
        while not await so():  # noqa: ASYNC110 — another process has no event to wait for
            await asyncio.sleep(0.05)


async def _came(bridge: Running, *texts: str) -> None:
    async def _all() -> bool:
        return len(await bridge.received()) >= len(texts)

    await _until(_all)
    await asyncio.sleep(0.2)  # one that comes a second time would come now
    entries = await bridge.received()
    said = [json.dumps(entry) for entry in entries]
    assert len(said) == len(texts)
    assert all(text in one for text, one in zip(texts, said, strict=True))


async def test_noras_client_sends_reacts_and_reads_through_the_bridge(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        picture = OutboundAttachment(content=b"a picture", media_type="image/png", filename="a.png")
        sent = await nora.send(target=TARGET, text="hello", attachments=(picture,))
        assert sent.ok
        assert sent.platform_message_id
        assert (await nora.react(target=TARGET, emoji="👍", to_author="+85290000002",
                                 to_timestamp=1_766_620_800_000, to_message_id="3EB0AAAA")).ok
        assert await bridge.sent() == ["image", "react"]

        async with bridge.nora() as again:
            assert await again.send(target=TARGET, text="hello", attachments=(picture,)) == sent
        assert await bridge.sent() == ["image", "react"]

        assert (await nora.resolve_identity()).primary == "+85290000001"
        roster = await BridgeRoster(
            "whatsapp", BridgeEndpoint(bridge.address, GOOD)).roster(conversation_id=ROOM)
        assert roster.available
        assert roster.members == (frozenset({"+85290000001", "100000000000001"}),
                                  frozenset({"+85290000002", "100000000000002"}),
                                  frozenset({"100000000000003"}))
        health = await nora.health()
        assert (health.connected, health.degraded, health.detail) == (True, False, "")

        async def _reads(state: str) -> bool:
            return transport_state(await nora.health()) == state

        await bridge.ask("POST", "/break")  # the connection drops, and comes back by itself
        assert (await nora.send(target=TARGET, text="hello")).uncertain
        await _until(lambda: _reads("reconnecting"))
        await _until(lambda: _reads("up"))


async def test_a_bridge_killed_during_a_send_never_sends_it_again(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge:
        async with bridge.nora() as nora:
            await bridge.ask("POST", "/lose")
            sending = asyncio.create_task(nora.send(target=TARGET, text="hello"))
            await _until(bridge.sent)
            await bridge.ask("POST", "/restart")
            first = await sending
            assert (first.ok, first.uncertain) == (False, True)
        async with bridge.nora() as again:
            second = await again.send(target=TARGET, text="hello")
            assert (second.ok, second.uncertain) == (False, True)
        assert await bridge.sent() == ["text"]


async def test_a_message_given_before_the_bridge_is_connected_arrives_once(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    """The first seconds of each release: it answers, and WhatsApp does not know it yet."""
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        await bridge.ask("POST", "/stop")
        await bridge.ask("POST", "/late", seconds=2)
        starting = asyncio.create_task(bridge.ask("POST", "/start"))
        told = await nora.send(target=TARGET, text="hello")
        await starting
        assert (told.ok, told.uncertain) == (True, False)
        assert await bridge.sent() == ["text"]


@pytest.mark.parametrize("torn", ["", '99 1 {"envel'], ids=["whole", "half a line"])
async def test_a_broken_journal_closes_the_connection_and_is_told_until_it_is_mended(
    clean_pg_url: str, tmp_path: Path, torn: str,
) -> None:
    journal = tmp_path / "journal.jsonl"
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        async def _reads(state: str) -> bool:
            return transport_state(await nora.health()) == state

        await _until(lambda: _reads("up"))
        with journal.open("a") as file:
            file.write(torn)
        journal.chmod(0o444)
        await bridge.ask("POST", "/write", id="3EB0E001", text="held in memory")

        async def _told() -> bool:
            health = await nora.health()
            return (health.connected, transport_state(health)) == (False, "needs_a_person")

        await _until(_told)
        await bridge.ask("POST", "/write", id="3EB0E002", text="waits at WhatsApp")
        assert await bridge.ask("GET", "/starts") == {"starts": 1}
        journal.chmod(0o644)
        await _until(lambda: _reads("up"), 30)
        assert await bridge.ask("GET", "/starts") == {"starts": 2}
        await _came(bridge, "held in memory", "waits at WhatsApp")


@pytest.mark.parametrize("torn", ['99 1 {"envel', '99 1 {"envelope":1}\n'],
                         ids=["half a line", "a whole line that is wrong"])
async def test_a_line_torn_by_a_crash_costs_no_message_at_the_next_start(
    clean_pg_url: str, tmp_path: Path, torn: str,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        async def _up() -> bool:
            return transport_state(await nora.health()) == "up"

        await _until(_up)
        await bridge.ask("POST", "/write", id="3EB0E001", text="one")
        await _came(bridge, "one")
        await bridge.ask("POST", "/stop")
        with (tmp_path / "journal.jsonl").open("a") as file:
            file.write(torn)
        await bridge.ask("POST", "/start")
        await _until(_up)
        await bridge.ask("POST", "/write", id="3EB0E002", text="two")
        await _came(bridge, "one", "two")
        await bridge.ask("POST", "/restart")
        await _until(_up)
        await bridge.ask("POST", "/write", id="3EB0E003", text="three")
        await _came(bridge, "one", "two", "three")


async def test_what_people_write_reaches_nora_once_whoever_was_away(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    # No recogniser: she can ask nothing of it, and it still takes in what is said.
    async with _running(clean_pg_url, tmp_path, NORA_BRIDGE_RECOGNISER="") as bridge:
        async with aiohttp.ClientSession() as session, session.get(
                f"{bridge.address}/ready") as answer:
            assert (answer.status, (await answer.json())["ready"]) == (503, False)
        await bridge.ask("POST", "/write", id="3EB0C001", text="first")
        await _came(bridge, "first")
        await bridge.ask("POST", "/stop")
        await bridge.ask("POST", "/write", id="3EB0C002", text="second")
        await bridge.ask("POST", "/start")
        await bridge.ask("POST", "/write", id="3EB0C002", text="second")
        await bridge.ask("POST", "/write", id="3EB0C003", text="third")
        await _came(bridge, "first", "second", "third")


async def test_nothing_said_elsewhere_is_quoted_into_a_room(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    """A stranger chose the same id for a message of theirs, and the bridge has seen it."""
    async def _acts(nora: BridgeAdapter) -> list[bool]:
        sent = await nora.send(target=TARGET, text="hello", quote=OutboundQuote(
            1_766_620_800_000, "+85290000002", "3EB0F001"))
        assert not sent.uncertain
        return [sent.ok, (await nora.react(
            target=TARGET, emoji="👍", to_author="+85290000002",
            to_timestamp=1_766_620_800_000, to_message_id="3EB0F001")).ok]

    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        for chat in ("85290000009@s.whatsapp.net", "120363000000000009@g.us"):
            await bridge.ask("POST", "/write", id="3EB0F001", text="private", room=chat)
        await bridge.ask("POST", "/write", id="3EB0F002", text="first")
        await _came(bridge, "first")
        assert await _acts(nora) == [False, False]
        await bridge.ask("POST", "/write", id="3EB0F001", text="second")
        await _came(bridge, "first", "second")
        assert await _acts(nora) == [True, True]
        reply, reaction = [one["about"] for one in await bridge.ask("GET", "/sent")]
    assert reply["quotes"] == "second"
    assert reaction["key"]["remoteJid"] == ROOM


async def test_a_bridge_that_is_asked_to_stop_ends_what_it_does_and_keeps_what_it_was_given(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        await bridge.ask("POST", "/hold", seconds=1)
        sending = asyncio.create_task(nora.send(target=TARGET, text="hello"))
        await _until(bridge.sent)
        await bridge.ask("POST", "/write", id="3EB0D001", text="first")
        ended = await bridge.ask("POST", "/ask-to-stop")
        assert (ended["code"], ended["seconds"] < 4.5, (await sending).ok) == (0, True, True)
        await bridge.ask("POST", "/start")
        await _came(bridge, "first")
        ended = await bridge.ask("POST", "/ask-to-stop")  # with nothing under way
        assert (ended["code"], ended["seconds"] < 4.5) == (0, True)
        assert await bridge.sent() == ["text"]


async def test_a_second_stop_signal_ends_the_bridge_at_once(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        await bridge.ask("POST", "/hold", seconds=20)
        sending = asyncio.create_task(nora.send(target=TARGET, text="hello"))
        await _until(bridge.sent)
        ended = await bridge.ask("POST", "/ask-to-stop", twice=True)
        assert (ended["code"], ended["seconds"] < 4.5, (await sending).ok) == (1, True, False)


async def test_the_bridge_outlives_the_connections_postgres_closes(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    others = "datname = current_database() AND pid <> pg_backend_pid() AND query ILIKE"

    async def _closed(which: str) -> int:
        async with engine.connect() as conn:
            return len((await conn.execute(sa.text(
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE {which}"  # noqa: S608
            ))).all())

    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        assert (await nora.send(target=TARGET, text="hello")).ok
        assert await _closed(f"{others} '%' AND state = 'idle'")
        assert (await nora.send(target=TARGET, text="hello")).ok
        async with engine.begin() as conn:  # one that is in use, before anything is written down
            await conn.execute(sa.text("LOCK TABLE bridge_action IN ACCESS EXCLUSIVE MODE"))
            waiting = asyncio.create_task(nora.send(target=TARGET, text="hello"))
            waits = f"{others} '%bridge_action%' AND wait_event_type = 'Lock'"
            await _until(lambda: _closed(waits))
        assert (await waiting).ok  # it was not begun, so it is asked again, and goes out once
        await bridge.ask("POST", "/write", id="3EB0E001", text="first")
        await _came(bridge, "first")
        assert (await nora.send(target=TARGET, text="hello")).ok
        assert await bridge.sent() == ["text"] * 4
        assert await bridge.ask("GET", "/starts") == {"starts": 1}
    await engine.dispose()


async def test_a_bridge_that_never_had_an_account_is_linked_once_nora_says_it_is_the_first(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    """Running Nora's own loop over the record and the bridge, from nothing to a sent message."""
    engine, browser, id_ = create_sql_engine(clean_pg_url), Browser(), uuid4()
    store, desk = SqlRelinks(engine), ConnectionDesk(engine)
    async with _running(
        clean_pg_url, tmp_path, STAND_IN_NEVER_LINKED="1",
    ) as bridge, bridge.nora() as nora:
        async def _waits() -> bool:
            try:
                await nora.resolve_identity()
            except BridgeNotSetUpError:
                return True
            except BridgeUnavailableError:  # it is starting
                return False
            raise AssertionError("it has an account")

        await _until(_waits)
        assert await nora.link_again("l0") == ("no_number", None)

        loop = Relinking(store, BridgeAdapter("whatsapp", BridgeEndpoint(bridge.address, GOOD)),
                         desk)
        await store.ask_relink(id_, person_id="carol", key=browser.key, first=True)

        async def _is(state: str) -> str | None:
            await loop.once()
            found = await store.watch_relink(id_, person_id="carol", everything=True)
            assert found is not None
            assert found.state in ("asked", "showing", "joining", "linked")
            return (found.sealed or "linked") if found.state == state else None

        await _until(lambda: _is("showing"))
        assert browser.opens(str(await _is("showing")), str(id_))[0].startswith("1111111")
        assert not await desk.has_account("whatsapp")
        await bridge.ask("POST", "/scan", seconds=0)
        await _until(lambda: _is("linked"))
        assert await desk.has_account("whatsapp")
        facts = (await SqlConnections(engine).connection_facts())["whatsapp"]
        assert (facts.account_key, facts.account_name) == ("+85290000001", "… 0001")
        assert await bridge.ask("GET", "/starts") == {"starts": 2}
        assert await nora.link_again("l2", first=True) == ("working", None)
        assert (await nora.send(target=TARGET, text="hello")).ok
    await engine.dispose()


async def test_a_bridge_that_could_not_start_with_a_session_links_none(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    async with _running(
        clean_pg_url, tmp_path, STAND_IN_NEVER_LINKED="1", NORA_BRIDGE_ACCOUNT_KEY="",
    ) as bridge, bridge.nora() as nora:
        async def _answers() -> bool:
            with suppress(BridgeUnavailableError):
                return bool(await nora.link_again("l1", first=True))
            return False

        await _until(_answers)
        assert await nora.link_again("l1", first=True) == ("failed", None)
        assert await bridge.ask("GET", "/starts") == {"starts": 1}


@pytest.mark.parametrize("installed", [False, True], ids=["just scanned", "about to restart"])
async def test_a_signed_out_account_is_linked_again_by_its_code_whoever_else_asks(
    clean_pg_url: str, tmp_path: Path, installed: bool,
) -> None:
    async with _running(clean_pg_url, tmp_path) as bridge, bridge.nora() as nora:
        assert await nora.link_again("l0") == ("working", None)
        await bridge.ask("POST", "/sign-out")
        told = tmp_path / "session/link.json"

        async def _signed_out() -> bool:
            return transport_state(await nora.health()) == "needs_a_person"

        async def _connected() -> bool:
            return (await nora.health()).connected

        async def _shows() -> bool:
            state, code = await nora.link_again("l1")
            assert state in ("starting", "showing")
            return bool(code)

        async def _linked() -> bool:
            with suppress(BridgeUnavailableError):  # it starts anew with the new session
                state, code = await nora.link_again("l1")
                assert (state in ("joining", "linked"), code) == (True, None)
                return state == "linked"
            return False

        await _until(_signed_out)
        async def _reached() -> bool:
            named = json.loads(told.read_text())
            return bool(named["next"]) if installed else named["state"] == "taken"

        await _until(_shows)
        await bridge.ask("POST", "/scan", seconds=0 if installed else 1)
        await _until(_reached)
        assert await nora.link_again("l2") == ("working", None)
        await _until(_linked)
        await _until(_connected)
        assert (await nora.send(target=TARGET, text="hello")).ok
