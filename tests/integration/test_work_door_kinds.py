"""What `nora work-door` does with each kind of work, with two asks at once, with work another
process holds and with a process that was killed. The model is a server that says a set reply."""

from __future__ import annotations

import asyncio
import json
import signal
import sys
import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import aiohttp
import pytest
import sqlalchemy as sa
import tomli_w

from nora.app import work_door
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_STIMULUS_CLAIM, INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.obs.metrics import Metrics
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.serving import bridge_services
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.platform.telegram.parser import BotSelf
from nora.testing.telegram_bot_api import FakeBotApi
from tests.infra.test_retrieval_scope import claim_values
from tests.integration.test_work_door import make as make
from tests.integration.work_door_world import (
    ACCOUNT,
    HERS_RECOGNISED,
    KEY,
    ROOM,
    SELF,
    UNIT,
    Model,
    SqlBridgeStore,
    change,
    message,
    record,
    rows,
    states,
)

pytestmark = pytest.mark.integration

SOON = {"quiet_seconds": 0, "cue_quiet_seconds": 0, "batch_min": 1, "cooldown_seconds": 0}


@pytest.fixture
async def model(aiohttp_server):
    served = Model()
    served.url = str((await aiohttp_server(served.app())).make_url("/v1"))
    yield served
    served.answers.set()


def _at(answer: dict) -> datetime:
    assert answer["state"] == "later", answer
    return datetime.fromisoformat(answer["at"])


async def _remind(store: SqlBridgeStore, at: datetime) -> None:
    await SqlCognitiveGraph(store._engine).create(INTENTION, {
        "id": "generated-reminder", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal", "origin_room": KEY,
        "asserted_at": at - timedelta(hours=1), "owner": "nora", "owed_to": "ash",
        "identities": ["ash"], "form": "achieve", "done_when_form": "act_event",
        "done_when": {"act": "fixture"}, "delivery_mode": "choose_moment",
        "trigger": {"kind": "time", "at": at.isoformat(), "zone": "UTC"}})


@pytest.mark.parametrize("by", ["its own kinds", "sweep"])
async def test_a_due_reminder_is_published_and_said_once(make, model, by):
    world = make(llm={"base_url": model.url}, heartbeat={"enabled": True})
    async with world.door() as door:
        await _remind(door.deps.bridge_runtime.store, datetime.now(UTC) - timedelta(minutes=2))
        for _ in range(2):
            if by == "sweep":
                status, answer = await door.ask({"kind": "sweep"})
                # What the reminder left her to think about waits a day for company.
                assert status == 200 and _at(answer) > datetime.now(UTC) + timedelta(hours=23)
            else:
                assert await door.work("due_time", UNIT) == {"state": "done"}
                assert await door.work("reminder", UNIT) == {"state": "done"}
            assert world.bridge.spoken == ["generated reply"]


async def test_a_reminder_that_failed_rests_as_at_home_whichever_process_is_asked_next(make, model):
    world = make(llm={"base_url": model.url}, heartbeat={"enabled": True})
    model.refuses = True
    async with world.door() as door:
        await _remind(door.deps.bridge_runtime.store, datetime.now(UTC) - timedelta(minutes=2))
        await door.work("due_time", UNIT)
        again = _at(await door.work("reminder", UNIT))
        assert timedelta(seconds=55) < again - datetime.now(UTC) <= timedelta(seconds=60)
        tried = len(model.calls)
    model.refuses = False
    async with world.door() as door:  # the next process, which remembers nothing
        assert _at(await door.work("reminder", UNIT)) == again
        assert (len(model.calls), world.bridge.spoken) == (tried, [])
        await change(door.deps.bridge_runtime.store,
                     "UPDATE graph_stimulus_claim SET settled = settled - interval '60 seconds'")
        assert await door.work("reminder", UNIT) == {"state": "done"}
        assert world.bridge.spoken == ["generated reply"]


async def test_a_failing_review_is_tried_by_the_sweep_and_by_no_other_ask(make, model):
    world = make(llm={"base_url": model.url}, cognition=SOON)
    model.refuses = True
    ended = datetime.now(UTC) - timedelta(hours=1)
    async with world.door() as door:
        await SqlCognitiveGraph(door.deps.bridge_runtime.store._engine).create(CLAIM, {
            **claim_values("generated-guess"), "unit": UNIT, "origin_room": None, "part": "guess",
            "prediction": "Generated prediction", "window_end": ended,
            "asserted_at": ended - timedelta(hours=1)})
        # The next look it would ask for is one more that nobody paces.
        assert await door.work("reflection", UNIT) == {"state": "done"}
        assert model.calls == []
        assert await door.ask({"kind": "sweep"}) == (200, {"state": "done"})
        assert (tried := len(model.calls)) > 0
    async with world.door() as door:  # the next process, which remembers no failure
        assert await door.work("reflection", UNIT) == {"state": "done"}
        assert len(model.calls) == tried


async def test_a_sweep_also_does_the_upkeep_and_an_ordinary_ask_does_not(make):
    async with make(store={"prune_enabled": True, "max_per_conversation": 1}).door() as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "see you"), message(42, "all on Sunday"))
        await door.work("room", KEY)
        lines = sa.text("SELECT count(*) FROM messages")
        async with store._engine.connect() as conn:
            assert await conn.scalar(lines) == 2
        assert (await door.ask({"kind": "sweep"}))[0] == 200
        async with store._engine.connect() as conn:
            assert await conn.scalar(lines) == 1


async def test_a_due_time_ahead_is_answered_with_its_time(make):
    async with make().door() as door:
        due = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(hours=3)
        await _remind(door.deps.bridge_runtime.store, due)
        assert _at(await door.work("due_time", UNIT)) == due


async def test_what_was_said_is_reflected_on_once(make, model):
    world = make(llm={"base_url": model.url}, cognition=SOON)
    async with world.door() as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "see you all on Sunday"))
        assert await door.work("room", KEY) == {"state": "done"}
        assert model.calls == []
        assert await door.work("reflection", UNIT) == {"state": "done"}
        assert (calls := len(model.calls)) > 0
        assert await door.work("reflection", UNIT) == {"state": "done"}
        assert len(model.calls) == calls and world.bridge.spoken == []
        async with store._engine.connect() as conn:
            assert set((await conn.scalars(sa.select(GRAPH_STIMULUS_CLAIM.c.state))).all()) == {
                "closed"}


async def test_a_unit_still_talking_is_reflected_on_when_its_quiet_ends(make, model):
    world = make(llm={"base_url": model.url}, cognition={**SOON, "quiet_seconds": 1800,
                                                        "cue_quiet_seconds": 1800})
    async with world.door() as door:
        said = message(41, "see you all on Sunday")
        await record(door.deps.bridge_runtime.store, said)
        await door.work("room", KEY)
        at = _at(await door.work("reflection", UNIT))
        assert abs(at.timestamp() - said.sent_ms / 1000 - 1800) < 60
    assert model.calls == []


async def test_of_two_asks_for_one_room_one_works_and_the_other_says_when(make, model):
    world = make(llm={"base_url": model.url})
    async with world.door() as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "nora hello"))
        model.answers.clear()
        first = asyncio.ensure_future(door.work("room", KEY))
        await model.called.wait()
        [_, turn] = await rows(store)
        assert _at(await door.work("room", KEY)) >= turn["leased_until"]
        model.answers.set()
        assert await first == {"state": "done"}
        assert world.bridge.spoken == ["generated reply"]


async def test_work_that_is_soon_due_is_waited_for_and_later_work_is_named(make, model):
    world = make(llm={"base_url": model.url})
    async with world.door() as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "nora hello"))
        await change(store, "UPDATE bridge_work SET due_at = now() + interval '60 seconds'")
        [row] = await rows(store)
        assert _at(await door.work("room", KEY)) == row["due_at"]
        await change(store, "UPDATE bridge_work SET due_at = now() + interval '1 second'")
        assert await door.work("room", KEY) == {"state": "done"}
        assert world.bridge.spoken == ["generated reply"]


async def test_a_busy_rooms_turn_waits_unspent_for_its_next_try(make, model):
    world = make(llm={"base_url": model.url})
    async with world.door() as door:
        store = door.deps.bridge_runtime.store
        holds = SqlRoomHolds(store._engine)
        assert await holds.take(KEY, "another pass")
        await record(store, message(41, "nora hello"))
        answer = await door.work("room", KEY)
        [_, turn] = await rows(store)
        assert _at(answer) == turn["due_at"]
        assert (turn["state"], turn["attempts"], model.calls) == ("pending", 0, [])
        await holds.release(KEY, "another pass")
        assert await door.work("room", KEY) == {"state": "done"}
        assert world.bridge.spoken == ["generated reply"]


async def test_work_a_dead_process_left_is_free_when_its_lease_and_the_hold_have_ended(make):
    async with make().door() as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "nora hello"))
        assert await store.claim_next(owner="dead", lease_seconds=40) is not None
        [row] = await rows(store)
        assert _at(await door.work("room", KEY)) == row["leased_until"]
        assert await SqlRoomHolds(store._engine, seconds=90).take(KEY, "dead")
        async with store._engine.connect() as conn:
            held = await conn.scalar(sa.text("SELECT held_until FROM room_hold"))
        assert _at(await door.work("room", KEY)) == held > row["leased_until"]


async def test_a_platform_that_is_away_makes_its_room_unavailable(make):
    async with make().door() as door:
        await record(door.deps.bridge_runtime.store, message(41, "nora hello"))
        assert await door.work("room", "signal:elsewhere") == {"state": "unavailable"}
        assert await door.work("reminder", UNIT) == {"state": "unavailable"}  # turned off
        assert await states(door.deps.bridge_runtime.store) == [("ingest", "pending")]


async def test_only_a_rooms_own_platform_is_brought_back_and_once_for_a_sweep(make, monkeypatch):
    monkeypatch.setattr(work_door, "_PLATFORM_SECONDS", 0.2)
    async with make().door() as door:
        registry, asked = door.deps.registry, []
        adapter, identity = registry.get("telegram"), registry.identity_for("telegram")

        async def away():
            asked.append("telegram")
            await asyncio.Event().wait()

        monkeypatch.setattr(adapter, "resolve_identity", away)
        registry.states["telegram"] = "degraded"
        store = door.deps.bridge_runtime.store
        for room in ("-1009000000002", ROOM):
            await record(store, replace(message(41, "nora hello"), conversation_id=room))
        assert (await door.work("reflection", UNIT))["state"] != "unavailable"
        assert await door.work("due_time", UNIT) == {"state": "done"}
        assert asked == []
        assert await door.ask({"kind": "sweep"}) == (503, {"state": "unavailable"})
        assert asked == ["telegram"]

        async def back():
            return identity

        monkeypatch.setattr(adapter, "resolve_identity", back)
        await asyncio.sleep(0.2)  # the rest after a try that failed
        await door.work("room", KEY)
        assert registry.is_live("telegram")


@pytest.mark.parametrize("body", [
    {"kind": "nothing", "key": "x"}, {"kind": "room"}, [], {"Records": [{}, {}]}])
async def test_a_request_it_cannot_read_is_refused(make, body):
    async with make().door() as door:
        assert (await door.ask(body))[0] == 400


async def test_a_queues_message_is_taken_out_of_its_event(make):
    async with make().door() as door:
        event = {"Records": [{"messageId": "1", "eventSource": "aws:sqs",
                              "body": json.dumps({"kind": "room", "key": KEY})}]}
        assert await door.ask(event) == (200, {"state": "done"})


async def _killed_in_the_middle(config, port: int, model: Model) -> None:
    """Run the command, ask for the room and kill the process while the model holds its call."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "--config", str(config), "work-door", "--port", str(port),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(40), aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}"
            while True:
                try:
                    async with http.get(f"{url}/live"):
                        break
                except aiohttp.ClientError:
                    assert process.returncode is None
                    await asyncio.sleep(0.05)  # another process's start is polled state
            asked = asyncio.ensure_future(http.post(
                f"{url}/work", json={"kind": "room", "key": KEY}))
            await model.called.wait()
            process.send_signal(signal.SIGKILL)
            with pytest.raises(aiohttp.ClientError):
                await asked
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()


async def test_a_turn_whose_process_was_killed_is_taken_up_once_its_hold_has_ended(
    make, model, tmp_path, aiohttp_server, unused_tcp_port, clean_pg_url,
):
    """The bridge's own action service answers here, since what it recorded decides whether a
    turn may run again."""
    telegram = FakeBotApi(token="7000000001:GENERATED")  # noqa: S106 — generated
    telegram.add_chat({"id": int(ROOM), "type": "supergroup", "title": "Family"})
    api = str((await aiohttp_server(telegram.app())).make_url("")).rstrip("/")
    store = SqlBridgeStore(create_sql_engine(clean_pg_url))
    bridge = TelegramBridge(TelegramBridgeConfig(
        account_key=ACCOUNT, services=bridge_services(HERS_RECOGNISED),
        bot_token=telegram.token, api_base=api, port=0,
        redis_url="", database_url=clean_pg_url, journal_path=tmp_path / "journal" / "t.jsonl",
        projection_dir=tmp_path, correlation_key=b"generated", key_version=1,
        intake=IntakeSettings("http://127.0.0.1:1", "unused")),
        api=BotApi(telegram.token, base_url=api), redis_client=None, store=store,
        metrics=Metrics())
    bridge.me = BotSelf(int(SELF), frozenset({"nora_test_bot"}))
    world = make(llm={"base_url": model.url})
    cfg = tomllib.loads(world.config.read_text())
    cfg["platforms"]["telegram"]["base_url"] = str(
        (await aiohttp_server(bridge.routes())).make_url("")).rstrip("/")
    world.config.write_text(tomli_w.dumps(cfg))
    await record(store, message(41, "nora hello"))
    model.answers.clear()
    await _killed_in_the_middle(world.config, unused_tcp_port, model)
    model.answers.set()
    try:
        async with world.door() as door:
            [_, turn] = await rows(store)
            assert turn["state"] == "running"
            assert _at(await door.work("room", KEY)) >= turn["leased_until"]
            assert telegram.sent == []
            await change(store, "UPDATE bridge_work SET leased_until = now() - interval '1 s'"
                                " WHERE state = 'running'")
            await change(store, "UPDATE room_hold SET held_until = now() - interval '1 s'")
            assert await door.work("room", KEY) == {"state": "done"}
            assert await door.work("room", KEY) == {"state": "done"}
            assert [sent["params"]["text"] for sent in telegram.sent] == ["generated reply"]
    finally:
        await bridge.close()
        await store._engine.dispose()
