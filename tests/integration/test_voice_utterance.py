"""What the wake gate heard, handed over at Nora's private door over a real Postgres: taken in as
the speaker's own message in the server's one voice room, once, and nowhere else."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import aiohttp
import pytest
import sqlalchemy as sa

from nora.app.api import build_private_door, private_operations
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_EVENT, BRIDGE_WORK
from nora.obs.metrics import Metrics
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.voice import wire
from nora.voice.adapters import utterances
from nora.web.v1.services import Services, issue_service_credential
from tests.voice_worlds import served

GUILD, ROOM = "411111111111111111", "422222222222222222"
VOICE_ROOM, SPEAKER = "499999999999999999", "433333333333333333"
WORDS = "喂 Nora 聽日天氣點"
GATE, _GATE = issue_service_credential()
ELSEWHERE, _ELSEWHERE = issue_service_credential()
WAKE = ServiceRegistration(
    name="voice-wake", contracts=frozenset({ContractName.INTAKE}),
    kinds=frozenset({"intake.woken_utterance"}), sources=frozenset({"discord"}))


def _ago(**length) -> str:
    return (datetime.now(UTC) - timedelta(**length)).isoformat()


def _said(heard_at: str, **changed) -> dict:
    return {"id": "utterance-1", "kind": "woken_utterance", "subject": GUILD,
            "platform": "discord", "voice_room": VOICE_ROOM, "account": SPEAKER, "words": WORDS,
            "heard_at": heard_at, **changed}


class _Door:
    """The private door of a Nora that hears Discord over a bridge, or herself."""

    def __init__(self, engine, mode: str) -> None:
        self.engine, self.handed_on, self.breaks = engine, [], False
        self.heard_at = datetime.now(UTC).replace(microsecond=0)
        self.store = SqlBridgeStore(engine)

        async def _hand_on(message: NormalizedMessage) -> None:
            if self.breaks:
                raise RuntimeError("the process ends here")
            self.handed_on.append(message)

        cfg = SimpleNamespace(platforms=SimpleNamespace(discord=SimpleNamespace(
            enabled=True, mode=mode, account_key="account")))
        room_of = {GUILD: f"{GUILD}/{ROOM}"}.get
        deps = SimpleNamespace(
            registry=AdapterRegistry(adapters={}, identities={}), record_store=FakeRecordStore(),
            doctrine_store=None, bridge_runtime=SimpleNamespace(store=self.store),
            woken_utterances=wire.woken(cfg, self.store, _hand_on, room_of), voice_events=None)
        self.app = build_private_door(
            routes=(), operations=private_operations(deps), metrics=Metrics(), token="",
            services=Services([(WAKE, _GATE), (
                ServiceRegistration(name="other", contracts=WAKE.contracts, kinds=WAKE.kinds),
                _ELSEWHERE)]))
        self.address = ""

    async def send(self, credential: str = GATE, **changed) -> tuple[int, str | None, dict]:
        async with aiohttp.ClientSession() as session, session.post(
                self.address + "/v1/intake/operations", json=_said(**{
                    "heard_at": self.heard_at.isoformat(), **changed}),
                headers={"Authorization": f"Bearer {credential}"}) as answer:
            told = await answer.json()
            return answer.status, told.get("outcome"), told.get("payload") or {}

    async def rows(self, table) -> list:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(table))).mappings())


@pytest.fixture(params=["bridge", "direct"])
async def door(request, clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    one = _Door(engine, request.param)
    async with served(one.app) as one.address:
        yield one
    await engine.dispose()


def _message(door: _Door, work: list) -> dict:
    """The message as whoever takes it on receives it, in either mode."""
    if door.handed_on:
        one = door.handed_on[0]
        return {"conversation_id": one.conversation_id, "sender_id": one.sender_id,
                "sender_name": one.sender_name, "body": one.body, "voice": one.voice,
                "voice_room": one.voice_room,
                "timestamp": one.timestamp, "raw": one.raw}
    message = json.loads(work[0]["payload"]["envelope"]["message"]) if isinstance(
        work[0]["payload"]["envelope"]["message"], str) else (
            work[0]["payload"]["envelope"]["message"])
    return {name: message[name] for name in (
        "conversation_id", "sender_id", "sender_name", "body", "voice", "voice_room",
        "timestamp", "raw")}


async def test_an_utterance_sent_twice_is_the_speakers_one_message_in_the_voice_room(door):
    first, again = await door.send(), await door.send()

    assert (first[:2], again[:2]) == ((200, "complete"), (200, "complete"))
    assert first[2] == again[2]
    work = await door.rows(BRIDGE_WORK)
    assert len(work) + len(door.handed_on) == 1
    assert _message(door, work) == {
        "conversation_id": f"{GUILD}/{ROOM}", "sender_id": SPEAKER, "sender_name": None,
        "body": WORDS, "voice": True, "voice_room": VOICE_ROOM,
        "timestamp": int(door.heard_at.timestamp() * 1000),
        "raw": {"voice": True, "user_id": SPEAKER, "guild_id": GUILD,
                "voice_channel_id": VOICE_ROOM}}


async def test_a_server_without_a_voice_room_is_refused_and_nothing_is_kept(door, caplog):
    with caplog.at_level(logging.DEBUG):
        status, outcome, item = await door.send(subject="444444444444444444")

    assert (status, outcome, item["reason"]) == (200, "rejected", "no_voice_room")
    assert (await door.rows(BRIDGE_EVENT), await door.rows(BRIDGE_WORK), door.handed_on) == (
        [], [], [])
    assert "no conversation in policy.toml" in caplog.text


async def test_other_words_under_the_same_identity_are_refused_and_not_taken_in(door):
    await door.send()

    status, outcome, item = await door.send(words="something else")

    assert (status, outcome, item["reason"]) == (200, "rejected", "operation_conflict")
    assert len(await door.rows(BRIDGE_EVENT)) == 1


@pytest.mark.parametrize("changed", [
    {"words": "   "}, {"account": ""}, {"voice_room": None}, {"platform": "signal"},
    {"id": "a b"}, {"heard_at": "yesterday"}, {"text": "an old field"}])
async def test_a_body_the_contract_does_not_know_is_refused(door, changed):
    assert (await door.send(**changed))[0] == 400
    assert await door.rows(BRIDGE_EVENT) == []


@pytest.mark.parametrize("heard_at", [
    "2099-01-01T00:00:00Z", "9999-12-31T23:59:59-12:00", "0001-01-01T00:00:00+14:00",
    pytest.param({"minutes": 6}, id="six minutes ago"),
    pytest.param({"seconds": -30}, id="in half a minute")])
async def test_a_time_it_cannot_have_been_heard_at_is_refused_and_nothing_is_kept(door, heard_at):
    at = heard_at if isinstance(heard_at, str) else _ago(**heard_at)

    status, outcome, item = await door.send(heard_at=at)

    assert (status, outcome, item["reason"]) == (200, "rejected", "not_heard_now")
    assert (await door.rows(BRIDGE_EVENT), await door.rows(BRIDGE_WORK), door.handed_on) == (
        [], [], [])


async def test_one_the_gate_kept_as_long_as_it_can_is_taken_in(door):
    """Two transcriptions of 30 seconds, then six attempts of 5 with 15.5 seconds between."""
    assert (await door.send(heard_at=_ago(seconds=2 * 30 + 6 * 5 + 15.5)))[1] == "complete"


async def test_a_repeat_is_told_its_end_however_late_it_comes(door, monkeypatch):
    first = await door.send()
    monkeypatch.setattr(utterances, "_KEPT_AT_MOST", timedelta(0))

    assert await door.send() == first


async def test_only_a_service_registered_for_the_platform_tells_it(door):
    stranger = issue_service_credential()[0]

    assert (await door.send(stranger))[0] == 401
    assert (await door.send(ELSEWHERE))[:2] == (200, "denied")
    assert await door.rows(BRIDGE_EVENT) == []


async def test_no_line_of_the_log_holds_the_words(door, caplog):
    with caplog.at_level(logging.DEBUG):
        await door.send()
        await door.send(words=WORDS + " 呀")
        await door.send(id="utterance-2", subject="444444444444444444")

    assert not [line for line in caplog.messages if "聽日" in line and "INSERT" not in line]


@pytest.mark.parametrize("door", ["direct"], indirect=True)
async def test_one_whose_handing_on_broke_off_is_uncertain_and_never_handed_on_again(door):
    door.breaks = True
    assert (await door.send())[:2] == (503, "unavailable")
    door.breaks = False

    assert (await door.send())[:2] == (503, "uncertain")
    assert door.handed_on == []
