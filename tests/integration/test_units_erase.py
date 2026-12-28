"""`nora units erase`, with the files on disk and the queue of what arrives."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from nora.app import units_cli
from nora.app.bridge_reader import stream_name
from nora.app.units_cli import run_erase
from nora.config import load
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import SqlUnitErasure
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.queue import (
    CONSUMER_GROUP,
    StreamProducer,
    ensure_group,
    forget_rooms,
    held_of_rooms,
)
from tests.infra.unit_rows import GOING, NEXT, pg_template, sha

__all__ = ["pg_template"]

pytestmark = pytest.mark.asyncio

BOTH, PAPER = "a picture two units have", "a document two units have"


@pytest.fixture
async def world(clean_pg_url: str, example_config_path: Path, redis_client, monkeypatch):
    """Three units with the same people, and a picture and a document two of them have."""
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 0.0)
    pool = redis_client.connection_pool.connection_kwargs
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.setenv("NORA_REDIS_URL", f"redis://{pool['host']}:{pool['port']}")
    cfg = load(example_config_path, require_secrets=False)
    engine = create_sql_engine(clean_pg_url)
    async with engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        await conn.execute(sa.text(
            "UPDATE messages SET media_json = media_json || CAST(:more AS text) "
            "WHERE id IN (11, 22)"), {"more": json.dumps([{"sha256": sha(BOTH)}])})
        await conn.execute(sa.text(
            "UPDATE document_revision SET media = media || CAST(:more AS text) "
            "WHERE revision IN (11, 22)"), {"more": sha(PAPER)})
        await conn.execute(sa.text("DELETE FROM media_objects"))
        for words in ("picture-going", BOTH):
            await conn.execute(sa.text(
                "INSERT INTO media_objects (sha256, media_type, size, source, created_at_ms) "
                "VALUES (:sha, 'image/png', 1, 'message', 1)"), {"sha": sha(words)})
        # The registry says that somebody took its places away.
        await conn.execute(sa.text("UPDATE resource SET state = 'removed' WHERE key = 'going'"))
        await conn.execute(sa.text(
            "UPDATE setting SET text_value = 'x' WHERE text_value = 'going'"))
    blobs = await units_cli._blobs(cfg)
    for words in ("picture-going", "picture-next", BOTH, PAPER):
        assert await blobs.put(data=words.encode()) == sha(words)
    stream = stream_name("signal", cfg.platforms.signal.account_key)
    for unit in (GOING, NEXT):
        for _ in range(3):
            await redis_client.xadd(stream, {"e": json.dumps(
                {"platform": "signal", "conversation_id": unit.chat, "text": unit.words})})

    async def run(*, yes: bool = True, typed: str = "going", unit: str = "going") -> int:
        return await run_erase(cfg, clean_pg_url, example_config_path, unit, yes=yes,
                               asked=lambda _: typed)

    async def count(table: str) -> int:
        async with engine.connect() as conn:
            return int(await conn.scalar(sa.text(f"SELECT count(*) FROM {table}")))  # noqa: S608

    run.blobs, run.count, run.engine, run.cfg, run.stream = blobs, count, engine, cfg, stream
    yield run
    await engine.dispose()


async def test_it_counts_before_it_erases_and_asks_for_the_key(world, redis_client, capsys) -> None:
    assert await world(yes=False) == 0
    told = capsys.readouterr().out
    assert "messages: 1 (and 2 earlier versions)" in told
    assert "files: 1 of its own" in told and "2 that others have too" in told
    assert "queue: 3 arrivals" in told
    assert "words-of" not in told and "chat-going" not in told
    assert await world(typed="next") == 1
    assert await world.count("messages") == 3
    assert await redis_client.xlen(world.stream) == 6


async def test_the_files_and_arrivals_of_the_unit_go_and_what_others_have_stays(
    world, redis_client, capsys,
) -> None:
    assert await world() == 0, capsys.readouterr().out
    held = {words: await world.blobs.get(key=sha(words)) is not None
            for words in ("picture-going", "picture-next", BOTH, PAPER)}
    assert held == {"picture-going": False, "picture-next": True, BOTH: True, PAPER: True}
    entries = await redis_client.xrange(world.stream)
    left = [json.loads(fields[b"e"]) for _, fields in entries]
    assert {one["conversation_id"] for one in left} == {"chat-next"} and len(left) == 3
    assert await world.count(f"media_objects WHERE sha256 = '{sha(BOTH)}'") == 1
    assert await world.count("media_objects") == 1
    assert "nothing of the unit is left" in capsys.readouterr().out
    # Once more there is nothing to do, and nothing more is recorded.
    assert await world() == 0
    assert "nothing is held of going" in capsys.readouterr().out
    assert await world.count("managed_operation WHERE kind = 'erase_unit'") == 1


async def test_a_file_that_cannot_be_deleted_now_is_said_and_goes_with_the_next_run(
    world, capsys, monkeypatch,
) -> None:
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 3600.0)
    assert await world() == 1
    assert "still there: 1 files" in capsys.readouterr().out
    assert await world.count("messages") == 2
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 0.0)
    assert await world() == 0
    assert await world.blobs.get(key=sha("picture-going")) is None


@pytest.mark.parametrize(("change", "why"), [
    ("UPDATE unit SET is_primary = true WHERE key = 'going'", "it is the primary unit"),
    ("UPDATE resource SET kind = 'room', state = 'active' WHERE key = 'going'; "
     "UPDATE room SET key = 'going' WHERE unit_key = 'going'",
     "1 rooms or servers are still in it"),
    ("UPDATE setting SET text_value = 'going'", "the setting setting-11 names it"),
])
async def test_it_refuses_a_unit_that_is_still_in_use(
    world, capsys, change: str, why: str,
) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        for one in change.split("; "):
            await conn.execute(sa.text(one))
    assert await world() == 1
    assert why in capsys.readouterr().out
    assert await world.count("messages") == 3


@pytest.mark.parametrize("text", [
    '[units.going]\ntitle = "x"\n', '[[conversations]]\nid = "chat-going"\n',
    '[[conversations]]\nid = "elsewhere"\nunit = "going"\n'])
async def test_it_refuses_while_a_settings_file_names_the_unit_or_its_room(
    world, capsys, text: str,
) -> None:
    world.cfg.identity_file.write_text(text)
    assert await world() == 1
    assert f"{world.cfg.identity_file.name} names it or a room of it at" in capsys.readouterr().out
    assert await world.count("messages") == 3


async def test_it_refuses_to_go_on_once_another_unit_was_given_its_room(world, capsys) -> None:
    erasure = SqlUnitErasure(world.engine)
    await erasure.begin(await erasure.names_of("going"))
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        await conn.execute(sa.text(
            "UPDATE messages SET unit = 'next' WHERE conversation_id = 'chat-going'"))
    assert await world() == 1
    assert "another unit was given a room or server of it" in capsys.readouterr().out
    assert await world.count("messages") == 3


async def test_a_step_that_the_database_stops_is_said_and_the_next_run_goes_on(
    world, capsys, monkeypatch,
) -> None:
    async def refused(*_):
        raise DBAPIError("DELETE", {}, TimeoutError())

    with monkeypatch.context() as patch:
        patch.setattr(SqlUnitErasure, "erase_rows", refused)
        assert await world() == 1
    assert "the database stopped a step (TimeoutError)" in capsys.readouterr().out
    assert await world() == 0


async def test_a_bridge_that_sends_its_journal_again_brings_nothing_back(redis_client) -> None:
    stream = "nq:in:signal:default"

    def arrived(chat: str) -> Envelope:
        key = canonical_source_key("signal", "one", chat, "message", "1")
        return Envelope(
            platform="signal", account_key="one", kind="message", source_key=key,
            event_id=event_id(key, key=b"k", key_version=1), conversation_id=chat,
            conversation_type="group", sender_id="somebody", sender_name=None, sent_ms=1,
            received_ms=1, queued_ms=1, time_quality="upstream", message=None)

    bridge = StreamProducer(redis_client, stream)
    for chat in ("chat-going", "chat-next"):
        await bridge.enqueue(arrived(chat))
    # More than one page of them, taken by Nora or not.
    for number in range(600):
        await redis_client.xadd(stream, {"e": json.dumps(
            {"platform": "signal", "conversation_id": "chat-going", "n": number})})
    await redis_client.xadd(stream, {"e": "not an envelope"})
    await ensure_group(redis_client, stream)
    await redis_client.xreadgroup(CONSUMER_GROUP, "nora", {stream: ">"}, count=300)

    assert await held_of_rooms(redis_client, [stream], ["signal:chat-going"]) == 601
    assert await forget_rooms(redis_client, [stream], ["signal:chat-going"]) == 601
    await bridge.enqueue(arrived("chat-going"))

    assert await held_of_rooms(redis_client, [stream], ["signal:chat-going"]) == 0
    assert await redis_client.xlen(stream) == 2
