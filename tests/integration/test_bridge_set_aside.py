"""One queue entry Nora can never store does not stop its platform (nora-work#102): real Redis and
Postgres, each kind of bad entry between two good messages of the same room."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest
import sqlalchemy as sa
from redis.exceptions import ConnectionError as RedisConnectionError

from nora.app import bridge_outage
from nora.infra.sql.schema import BRIDGE_WORK
from nora.platform.bridge.envelope import Envelope
from nora.testing import ScriptedTurn
from tests.integration.test_bridge_outage import (
    Database,
    _finished,
    _running,
    _until,
    _well,
)
from tests.integration.test_bridge_outage import database as database
from tests.integration.test_bridge_queue import ACCOUNT, PLATFORM, _envelope, _pending, _produce
from tests.integration.test_bridge_queue import bridge as bridge

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_outage, "RETRY_SECONDS", 0.05)


def _entry(body: str = "a line between", **changed: Any) -> bytes:
    fields = {**_envelope(body, 2000).to_fields(), **changed}
    return json.dumps({k: v for k, v in fields.items() if v is not ...}).encode()


#: Each entry, the reason it is kept with, and what the parser or the store said.
BAD = {
    "a NUL in the text": ({"e": _entry("cut\x00here")}, "broken", "22P05"),
    "half a surrogate pair in the text": ({"e": _entry("cut\ud83d")}, "broken", "22P02"),
    "a NUL in a name of its own column": ({"e": _entry(sender_id="a\x00b")}, "broken", "22021"),
    "half a surrogate pair in its source": (
        {"e": _entry(source_key="a\ud83d")}, "broken", "UnicodeEncodeError"),
    "half a surrogate pair in a column": (
        {"e": _entry(sender_id="a\ud83d")}, "broken", "22000"),
    "a time past what a column holds": (
        {"e": _entry(received_ms=2**63)}, "broken", "22000"),
    "a room id past what its index holds": (
        {"e": _entry(conversation_id=base64.b85encode(bytes(
            (i * i * 7919 >> 3) % 256 for i in range(9000))).decode())}, "broken", "54000"),
    "an unknown version": ({"e": _entry(v=9)}, "unknown_version", "ValueError"),
    "no version": ({"e": _entry(v=...)}, "unknown_version", "ValueError"),
    "an unknown kind": ({"e": _entry(v=2, kind="dance")}, "unknown_kind", "ValueError"),
    "a missing field": ({"e": _entry(source_key=...)}, "broken", "KeyError"),
    "a time that is no number": ({"e": _entry(received_ms=float("inf"))}, "broken",
                                 "OverflowError"),
    "a trace that is none": ({"e": _entry(trace=[1])}, "broken", "AttributeError"),
    "not an object": ({"e": b"[]"}, "broken", "AttributeError"),
    "not JSON": ({"e": b"\xff\x00{"}, "broken", "UnicodeDecodeError"),
    "no envelope at all": ({b"\x00other": b"\xff"}, "broken", "TypeError"),
}


async def _kept(store: Any) -> list[Any]:
    async with store._engine.connect() as conn:
        return list((await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.event_id.is_(None)).order_by(BRIDGE_WORK.c.id))).mappings())


def _bytes(row: Any) -> dict[bytes, bytes]:
    return {base64.b64decode(k): base64.b64decode(v) for k, v in row["payload"]["fields"]}


async def _answering(harness_factory: Any) -> Any:
    harness = await harness_factory(script=[
        ScriptedTurn(tool_calls=[("message_send", {"text": "answer"})], final_text="answer")])
    harness._engagement._debounce._interval = 0.0  # both messages are tags of one room
    return harness


@pytest.mark.parametrize("kind", BAD)
async def test_a_bad_entry_is_kept_with_its_reason_and_the_messages_around_it_are_answered(
    bridge, harness_factory, kind,
):
    fields, reason, error = BAD[kind]
    harness = await _answering(harness_factory)
    store, redis, stream = bridge
    before, after = _envelope("nora before", 1000), _envelope("nora after", 3000)
    async with _running(bridge, harness) as (runtime, metrics, _):
        await _produce(redis, stream, before)
        sid = (await redis.xadd(stream, fields)).decode()
        await _produce(redis, stream, after)
        await _until(lambda: _finished(store, before.event_id), "the message before is worked")
        await _until(lambda: _finished(store, after.event_id), "the message after is worked")
        assert await _well(runtime)
        count, oldest = (await runtime.set_aside())[PLATFORM]
        assert count == 1 and oldest is not None and oldest >= 0
    assert metrics.get(
        "nora_bridge_queue_events_total", platform=PLATFORM, event="set_aside") == 1
    assert harness.sink.texts == ["answer", "answer"]
    [kept] = await _kept(store)
    assert (kept["state"], kept["platform"], kept["account_key"]) == (
        "failed_retained", PLATFORM, ACCOUNT)
    assert kept["result"] == {"set_aside": reason, "error": error}
    assert (kept["payload"]["stream"], kept["payload"]["stream_id"]) == (stream, sid)
    assert _bytes(kept) == {k.encode() if isinstance(k, str) else k: v for k, v in fields.items()}
    assert await _pending(redis, stream) == 0


@pytest.mark.parametrize("kind", ["a NUL in the text", "not JSON"])
async def test_a_store_that_is_away_sets_nothing_aside(
    bridge, harness_factory, database: Database, kind,
):
    """The bad entry comes first, so it is the one the reader meets the outage with."""
    fields, _reason, error = BAD[kind]
    harness = await _answering(harness_factory)
    store, redis, stream = bridge
    before, after = _envelope("nora before", 1000), _envelope("nora after", 3000)
    async with _running(bridge, harness) as (runtime, _, _):
        # Health is well before the reader has begun, so a message shows that it reads.
        await _produce(redis, stream, before)
        await _until(lambda: _finished(store, before.event_id), "the message before is worked")
        await database.refuse()
        await redis.xadd(stream, fields)
        await _produce(redis, stream, after)

        async def reading_fails() -> bool:
            return runtime.readers[0].outage.lasts

        await _until(reading_fails, "the reader met the outage")
        assert await _pending(redis, stream) >= 1, "it is not acknowledged"
        assert await runtime.set_aside() == {}, "not measured is not none"

        await database.admit()
        await _until(lambda: _finished(store, after.event_id), "the message after is worked")
        await _until(lambda: _well(runtime), "health is well again")
    assert harness.sink.texts == ["answer", "answer"]
    assert [row["result"]["error"] for row in await _kept(store)] == [error]
    assert await _pending(redis, stream) == 0


async def test_a_good_message_is_not_set_aside_when_only_its_session_dies(
    bridge, harness_factory, monkeypatch,
):
    """The next session works at once, so nothing but the error itself tells the two apart."""
    harness = await _answering(harness_factory)
    store, redis, stream = bridge
    message = _envelope("nora synthetic", 1000)
    register, killed = store.register_event, asyncio.Event()

    async def killed_once(conn: Any, **event: Any) -> Any:
        if not killed.is_set():
            killed.set()
            await conn.execute(sa.text("SELECT pg_terminate_backend(pg_backend_pid())"))
        return await register(conn, **event)

    monkeypatch.setattr(store, "register_event", killed_once)
    async with _running(bridge, harness):
        await _produce(redis, stream, message)
        await _until(lambda: _finished(store, message.event_id), "it is worked")
    assert killed.is_set() and harness.sink.texts == ["answer"]
    assert await _kept(store) == []


async def test_an_entry_is_acknowledged_only_once_it_is_kept_and_is_kept_once(
    bridge, harness, monkeypatch,
):
    store, redis, stream = bridge
    ack, seen = redis.xack, []

    async def lost_once(*args: Any) -> Any:
        seen.append([row["payload"]["stream_id"] for row in await _kept(store)])
        if len(seen) == 1:
            raise RedisConnectionError
        return await ack(*args)

    monkeypatch.setattr(redis, "xack", lost_once)
    async with _running(bridge, harness):
        sid = (await redis.xadd(stream, {"e": b"not JSON"})).decode()

        async def acknowledged() -> bool:
            return len(seen) == 2 and await _pending(redis, stream) == 0

        await _until(acknowledged, "it is acknowledged")
    assert seen == [[sid], [sid]]


async def test_the_kept_bytes_can_be_handed_in_again(bridge, harness_factory, monkeypatch):
    """What this Nora does not know, a repaired one takes from the bytes she kept."""
    harness = await _answering(harness_factory)
    store, redis, stream = bridge
    message = _envelope("nora from a newer bridge", 1000)
    entry = json.dumps({**message.to_fields(), "v": 9}).encode()
    async with _running(bridge, harness) as (runtime, _, _):
        await redis.xadd(stream, {"e": entry})

        async def is_kept() -> bool:
            return bool(await _kept(store))

        await _until(is_kept, "it is set aside")
        assert harness.sink.texts == []
        [kept] = await _kept(store)
        read = Envelope.from_fields
        monkeypatch.setattr(Envelope, "from_fields", lambda fields: read(
            {**fields, "v": 1} if fields["v"] == 9 else fields))
        await redis.xadd(stream, _bytes(kept))
        await _until(lambda: _finished(store, message.event_id), "it is worked")
        assert (await runtime.set_aside())[PLATFORM][0] == 1, "open until it is closed"
        async with store._engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == kept["id"]).values(state="cancelled"))
        assert (await runtime.set_aside())[PLATFORM] == (0, None)
    assert harness.sink.texts == ["answer"]
