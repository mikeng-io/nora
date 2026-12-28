"""`nora units erase`, with the files on disk and the queue of what arrives."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import signal
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
import sqlalchemy as sa
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import DBAPIError

from nora.app import units_cli
from nora.app.bridge_reader import stream_name
from nora.app.units_cli import run_erase
from nora.config import load
from nora.domain.computer import computer_unit_scope
from nora.infra.blobs import FilesystemBlobStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import SqlUnitErasure
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.queue import (
    CONSUMER_GROUP,
    StreamProducer,
    ensure_group,
    forget_unit,
    held_of_unit,
)
from nora.policy import bound_in
from tests.infra.unit_rows import (
    GOING,
    LAST,
    NEXT,
    everything,
    keep_files_in,
    pg_template,
    put_rules_back,
    sha,
)

__all__ = ["pg_template"]

pytestmark = pytest.mark.asyncio

BOTH, PAPER = "a picture two units have", "a document two units have"


@pytest.fixture
async def world(
    clean_pg_url: str, example_config_path: Path, tmp_path: Path, redis_client, monkeypatch,
):
    """Three units with the same people, and a picture and a document two of them have."""
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 0.0)
    pool = redis_client.connection_pool.connection_kwargs
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.setenv("NORA_REDIS_URL", f"redis://{pool['host']}:{pool['port']}")
    keep_files_in(tmp_path / "data", example_config_path)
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
        for words in ("picture-wedding", BOTH):
            await conn.execute(sa.text(
                "INSERT INTO media_objects (sha256, media_type, size, source, created_at_ms) "
                "VALUES (:sha, 'image/png', 1, 'message', 1)"), {"sha": sha(words)})
        # The registry says that somebody took its places away.
        await conn.execute(sa.text("UPDATE resource SET state = 'removed' WHERE slug = 'wedding'"))
    blobs = await units_cli._blobs(cfg)
    for words in ("picture-wedding", "picture-wedding-2", BOTH, PAPER):
        assert await blobs.put(data=words.encode()) == sha(words)
    stream = stream_name("signal", cfg.platforms.signal.account_key)
    for unit in (GOING, NEXT):
        for _ in range(3):
            await redis_client.xadd(stream, {"e": json.dumps(
                {"platform": "signal", "conversation_id": unit.chat, "text": unit.words})})

    async def run(*, yes: bool = True, typed: str = "wedding", unit: str = "wedding",
                  asked=None) -> int:
        return await run_erase(run.cfg, clean_pg_url, example_config_path, unit, yes=yes,
                               asked=asked or (lambda _: typed))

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
    assert "words-of" not in told and "chat-wedding." not in told
    assert await world(typed="wedding-2") == 1
    assert await world.count("messages") == 3
    assert await redis_client.xlen(world.stream) == 6


async def test_the_files_and_arrivals_of_the_unit_go_and_what_others_have_stays(
    world, redis_client, capsys,
) -> None:
    assert await world() == 0, capsys.readouterr().out
    held = {words: await world.blobs.get(key=sha(words)) is not None
            for words in ("picture-wedding", "picture-wedding-2", BOTH, PAPER)}
    assert held == {"picture-wedding": False, "picture-wedding-2": True, BOTH: True, PAPER: True}
    entries = await redis_client.xrange(world.stream)
    left = [json.loads(fields[b"e"]) for _, fields in entries]
    assert {one["conversation_id"] for one in left} == {"chat-wedding-2."} and len(left) == 3
    assert await world.count(f"media_objects WHERE sha256 = '{sha(BOTH)}'") == 1
    assert await world.count("media_objects") == 1
    assert "nothing of the unit is left" in capsys.readouterr().out
    # Once more there is nothing to do, and nothing more is recorded.
    assert await world() == 0
    assert "nothing is held of wedding" in capsys.readouterr().out
    assert await world.count("managed_operation WHERE kind = 'erase_unit'") == 1


async def test_nothing_of_another_unit_is_changed(world, redis_client, tmp_path: Path) -> None:
    """Its rows, its files as they lie on the disk and its entries in the queue."""
    async def theirs() -> tuple[dict[str, list[str]], dict[str, bytes], list]:
        rows = {table: [row for row in found if NEXT.in_row(row) or LAST.in_row(row)]
                for table, found in (await everything(world.engine)).items()}
        files = {name: path.read_bytes() for path in (tmp_path / "data").rglob("*")
                 if path.is_file() and sha("picture-wedding") not in (
                     name := "".join(path.parts))}
        entries = [one for one in await redis_client.xrange(world.stream)
                   if NEXT.chat in one[1][b"e"].decode()]
        return rows, files, entries

    await put_rules_back(world.engine)
    before = await theirs()
    assert len(before[1]) == 3 and len(before[2]) == 3
    assert await world() == 0
    assert await theirs() == before


async def test_a_part_that_the_database_refuses_ends_the_run_and_the_next_goes_on(
    world, capsys, monkeypatch,
) -> None:
    """Each part of a run in turn, on what the runs before it left."""
    parts = ["begin", "loosen", "quicken", "erase_rows", "drop_made", "settle", "finish"]
    did: list[str] = []

    def noted(name: str, *, refused: bool):
        real = getattr(SqlUnitErasure, name)

        async def call(*args, **more):
            did.append(name)
            if refused:
                raise DBAPIError("DELETE", {}, TimeoutError())
            return await real(*args, **more)
        return call

    for part in parts:
        did.clear()
        with monkeypatch.context() as patch:
            for name in parts:
                patch.setattr(SqlUnitErasure, name, noted(name, refused=name == part))
            assert await world() == 1, part
        told = capsys.readouterr().out
        assert told.endswith("the database stopped a step (TimeoutError); what went stays gone, "
                             "run it again to go on\n"), part
        assert "erased:" not in told and "nothing of the unit is left" not in told
        assert [name for name in parts if name in did] == parts[:parts.index(part) + 1]
    assert await world() == 0
    assert "nothing of the unit is left" in capsys.readouterr().out


async def test_a_queue_that_fails_or_a_file_that_cannot_go_ends_the_run_too(
    world, capsys, monkeypatch,
) -> None:
    async def lost(*_, **__):
        raise RedisConnectionError

    async def broken(*_, **__):
        raise OSError("the disk")

    with monkeypatch.context() as patch:
        patch.setattr(units_cli, "forget_unit", lost)
        assert await world() == 1
    assert "does not answer (ConnectionError); what went stays gone" in capsys.readouterr().out
    assert await world.count("messages") == 3
    with monkeypatch.context() as patch:
        patch.setattr(FilesystemBlobStore, "delete", broken)
        assert await world() == 1
    told = capsys.readouterr().out
    assert "the file store stopped at one of them (OSError)" in told and "erased:" not in told
    assert "still there: 1 files" in told and "the disk" not in told
    assert await world.count("unit_erasure") == 1
    assert await world() == 0
    assert "was begun and has not ended" in capsys.readouterr().out
    assert await world.blobs.get(key=sha("picture-wedding")) is None


async def test_rows_that_come_again_and_again_are_told_and_not_called_erased(
    world, capsys, monkeypatch,
) -> None:
    async def goes_on(*_) -> bool:
        return False

    with monkeypatch.context() as patch:
        patch.setattr(SqlUnitErasure, "erase_rows", goes_on)
        assert await world() == 1
    told = capsys.readouterr().out
    assert "still there: messages: 1 rows" in told and "not finished" in told
    assert "erased:" not in told


async def test_a_rule_that_refuses_the_change_of_a_shared_row_stops_it_before_anything_goes(
    world, capsys, redis_client,
) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE model_call ADD CONSTRAINT refuses CHECK (unit_key IS NOT NULL)"))
    assert await world() == 1
    assert "the database stopped a step (CheckViolationError)" in capsys.readouterr().out
    assert await world.count("messages") == 3 and await redis_client.xlen(world.stream) == 6
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_call DROP CONSTRAINT refuses"))
    assert await world() == 0


async def test_a_hash_that_a_message_only_quotes_is_no_file_of_it(world, capsys) -> None:
    """What a chat's platform sent, and the version of Nora's instructions, name no file."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        await conn.execute(sa.text("UPDATE messages SET raw_json = :raw WHERE id IN (11, 22)"),
                           {"raw": json.dumps({"doctrine": sha("what she goes by")})})
    assert await world(yes=False) == 0
    told = capsys.readouterr().out
    assert await world() == 0
    done = capsys.readouterr().out
    assert "files: 1 of its own" in told and "2 that others have too" in told
    assert "files: 1 deleted, 2 kept because something else names them" in done


async def test_a_file_that_cannot_be_deleted_now_is_said_and_goes_with_the_next_run(
    world, capsys, monkeypatch,
) -> None:
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 3600.0)
    assert await world() == 1
    assert "still there: 1 files" in capsys.readouterr().out
    assert await world.count("messages") == 2
    monkeypatch.setattr(units_cli, "PUT_GRACE_SECONDS", 0.0)
    assert await world() == 0
    assert await world.blobs.get(key=sha("picture-wedding")) is None


_PRIMARY = ("UPDATE unit SET is_primary = true "
            "WHERE id = (SELECT id FROM resource WHERE slug = 'wedding')")


@pytest.mark.parametrize(("change", "why"), [
    (_PRIMARY, "it is the primary unit"),
    # Its rows call the unit and its room by one id.
    ("UPDATE resource SET state = 'active' WHERE slug = 'wedding'; "
     "DELETE FROM space WHERE id = (SELECT id FROM resource WHERE slug = 'wedding')",
     "1 rooms or servers are still in it in the database"),
    ("UPDATE config_revision SET loaded_at = now() WHERE id = 11",
     "Nora still runs with a policy.toml that has it"),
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
    '[units.wedding]\ntitle = "x"\n', '[[conversations]]\nid = "chat-wedding."\n',
    '[[conversations]]\nid = "elsewhere"\nunit = "wedding"\n'])
async def test_it_refuses_while_a_settings_file_names_the_unit_or_its_room(
    world, capsys, text: str,
) -> None:
    world.cfg.identity_file.write_text(text)
    assert await world() == 1
    assert f"{world.cfg.identity_file.name} names it or a room of it at" in capsys.readouterr().out
    assert await world.count("messages") == 3


@pytest.mark.parametrize(("text", "why"), [
    ('[persons.somebody]\nname = "wedding"\n[admin]\npersons = ["wedding"]\n', None),
    ('persons = [', "cannot be read, so nobody can say what it names")])
async def test_a_person_called_as_the_unit_is_no_reason_and_a_broken_file_is(
    world, capsys, text: str, why: str | None,
) -> None:
    world.cfg.identity_file.write_text(text)
    assert await world() == (0 if why is None else 1)
    assert why is None or why in capsys.readouterr().out


async def test_it_refuses_a_unit_whose_server_another_unit_has_a_room_in(world, capsys) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        await conn.execute(sa.text(
            "UPDATE messages SET platform = 'discord', conversation_id = :room WHERE id = 22"),
            {"room": f"{GOING.guild}/theirs"})
    assert await world() == 1
    told = capsys.readouterr().out
    assert f"in the same Discord server ({GOING.guild})" in told and "nothing erased" in told
    assert await world.count("unit_erasure") == 0 and await world.count("music_queue") == 3


async def test_what_waits_from_a_channel_of_its_server_that_no_row_names_goes_too(
    world, redis_client, capsys,
) -> None:
    stream = stream_name("discord", world.cfg.platforms.discord.account_key)
    for unit in (GOING, NEXT):
        await redis_client.xadd(stream, {"e": json.dumps(
            {"platform": "discord", "conversation_id": f"{unit.guild}/new", "text": unit.words})})
    assert await world() == 0
    assert "queue: 4 arrivals of its rooms" in capsys.readouterr().out
    [(_, left)] = await redis_client.xrange(stream)
    assert NEXT.guild in left[b"e"].decode()


async def test_what_another_unit_holds_is_never_fewer_by_the_count_the_guide_compares(
    world, capsys,
) -> None:
    async def held() -> dict[str, int]:
        await world(unit="wedding-2", yes=False)
        said = capsys.readouterr().out.partition("\nfiles:")[0]
        return {table: int(rows) + int(earlier or 0) for table, rows, earlier in re.findall(
            r"^  (\w+): (\d+)(?: \(and (\d+) earlier)?", said, re.M)}

    before = await held()
    assert await world() == 0
    capsys.readouterr()
    after = await held()
    assert len(before) > 150
    assert {table for table, rows in before.items() if after.get(table, 0) < rows} == set()


async def test_it_names_the_computer_so_that_it_can_be_taken_away(world, capsys) -> None:
    assert await world(yes=False) == 0
    scope = computer_unit_scope("wedding")
    assert f"(nora-computer-{scope[:12]}, scope {scope})" in capsys.readouterr().out


async def test_it_refuses_to_go_on_once_another_unit_was_given_its_room(world, capsys) -> None:
    erasure = SqlUnitErasure(world.engine, bound_in)
    await erasure.begin(await erasure.names_of("wedding"))
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        await conn.execute(sa.text(
            "UPDATE messages SET unit = 'wedding-2' WHERE conversation_id = 'chat-wedding.'"))
    assert await world() == 1
    assert "another unit was given a room or server of it" in capsys.readouterr().out
    assert await world.count("messages") == 3


async def _moved_room(world, redis_client) -> None:
    """A room that this unit had until 2000 and another has since 6000, and what is known there."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = 'replica'"))
        for number, (at, unit) in enumerate((
                (1_000, "wedding"), (2_000, "wedding"), (6_000, "wedding-2")), 101):
            await conn.execute(sa.text(
                "INSERT INTO messages SELECT (jsonb_populate_record(m, jsonb_build_object("
                "'id', CAST(:id AS int), 'ts', CAST(:at AS int), 'unit', CAST(:unit AS text), "
                "'conversation_id', 'moved', 'graph_id', CAST(:id AS text), 'replaces', NULL, "
                "'media_json', NULL))).* FROM messages m WHERE id = 33"),
                {"id": number, "at": at, "unit": unit})
        for whose, at in (("ours", 1.5), ("either", 4), ("theirs", 7)):
            await conn.execute(sa.text(
                "INSERT INTO reminders SELECT (jsonb_populate_record(r, jsonb_build_object("
                "'id', gen_random_uuid(), 'conversation_id', 'moved', 'text', CAST(:id AS text), "
                "'created_at', to_timestamp(:at)))).* FROM reminders r LIMIT 1"),
                {"id": whose, "at": at})
    for whose, at in (("ours", 1_500), ("either", 4_000), ("theirs", 7_000)):
        await redis_client.xadd(world.stream, {"e": json.dumps({
            "platform": "signal", "conversation_id": "moved", "received_ms": at, "text": whose})})


async def test_what_cannot_be_told_apart_stays_is_counted_and_is_named(
    world, redis_client, capsys,
) -> None:
    await _moved_room(world, redis_client)
    assert await world(yes=False) == 0
    before = capsys.readouterr().out
    assert await world() == 0
    told = capsys.readouterr().out

    for said in (before, told):
        stays = said.partition("nobody can tell")[2]
        assert "  reminders: 1\n" in stays and "  the queue: 1\n" in stays
    assert "nothing of the unit is left" not in told
    entries = [json.loads(fields[b"e"]) for _, fields in await redis_client.xrange(world.stream)]
    assert [one["text"] for one in entries if one["conversation_id"] == "moved"] == [
        "either", "theirs"]
    assert await world.count("reminders WHERE text = 'ours'") == 0
    assert await world.count("reminders WHERE text IN ('either', 'theirs')") == 2
    # Nothing is left that would tell it, so the record of the erasing does.
    assert await world() == 0
    again = capsys.readouterr().out
    assert "nothing is held of wedding\n" in again and "  reminders: 1\n" in again


async def test_what_changed_while_the_key_was_typed_is_seen_before_anything_goes(
    world, capsys,
) -> None:
    url = world.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)

    def meanwhile(change: str):
        def typed(_: str) -> str:
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute("SET session_replication_role = 'replica'")
                conn.execute(change)
            return "wedding"
        return typed

    assert await world(asked=meanwhile(_PRIMARY)) == 1
    assert "it is the primary unit" in capsys.readouterr().out
    assert await world.count("messages") == 3 and await world.count("unit_erasure") == 0
    await world(asked=meanwhile("UPDATE unit SET is_primary = false"))
    capsys.readouterr()


async def test_two_runs_that_ask_at_once_erase_once_and_record_it_once(world, capsys) -> None:
    def other_first(_: str) -> str:
        with ThreadPoolExecutor(1) as apart:
            assert apart.submit(lambda: asyncio.run(world())).result() == 0
        return "wedding"

    assert await world(asked=other_first) == 0
    assert "nothing is held of wedding any more" in capsys.readouterr().out
    assert await world.count("managed_operation WHERE kind = 'erase_unit'") == 1


async def test_a_login_that_may_not_delete_arrivals_is_refused_before_anything_goes(
    world, capsys, monkeypatch,
) -> None:
    async def no(*_) -> bool:
        return False

    monkeypatch.setattr(units_cli, "may_forget", no)
    assert await world() == 1
    assert "`nora instance eraser on`" in capsys.readouterr().out
    assert await world.count("unit_erasure") == 0 and await world.count("messages") == 3


@pytest.mark.parametrize(("url", "password", "why"), [
    (None, "of-nobody", "the queue does not take the password in NORA_REDIS_ERASER_PASSWORD"),
    ("redis://nobody:x@{host}:{port}", "", "the queue does not take the login of Nora's own"),
    ("redis://127.0.0.1:1", "", "the queue of what arrives does not answer"),
])
async def test_a_queue_that_lets_nobody_in_is_named_before_anything_begins(
    world, capsys, monkeypatch, redis_client, example_config_path: Path, url: str | None,
    password: str, why: str,
) -> None:
    if url is not None:
        pool = redis_client.connection_pool.connection_kwargs
        monkeypatch.setenv("NORA_REDIS_URL", url.format(host=pool["host"], port=pool["port"]))
        world.cfg = load(example_config_path, require_secrets=False)
    monkeypatch.setenv("NORA_REDIS_ERASER_PASSWORD", password)
    assert await world() == 1
    said = capsys.readouterr().out
    assert why in said and "erased" in said
    assert "stays gone" not in said and "held of" not in said
    assert await world.count("unit_erasure") == 0 and await world.count("messages") == 3


async def test_the_command_logs_in_to_the_queue_as_the_eraser_where_it_has_its_password(
    example_config_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("NORA_REDIS_URL", "redis://nq-consumer:of-nora@redis:6379/0")

    def login() -> tuple[str, str, str, int, int]:
        queue = units_cli._queue(load(example_config_path, require_secrets=False))
        held = queue.client.connection_pool.connection_kwargs
        return tuple(held[name] for name in ("username", "password", "host", "port", "db"))

    assert login() == ("nq-consumer", "of-nora", "redis", 6379, 0)
    monkeypatch.setenv("NORA_REDIS_ERASER_PASSWORD", "of-the-eraser")
    assert login() == ("nq-eraser", "of-the-eraser", "redis", 6379, 0)


@pytest.mark.parametrize("begun", [False, True])
async def test_a_run_that_somebody_stops_says_how_to_go_on(
    world, capsys, monkeypatch, begun: bool,
) -> None:
    at = asyncio.Event()

    async def waits(*_, **__):
        at.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(SqlUnitErasure, "erase_rows" if begun else "count", waits)
        task = asyncio.create_task(world())
        await at.wait()
        task.cancel()
        assert await task == 130
    told = capsys.readouterr().out
    assert told.endswith("stopped; what went stays gone, run it again to go on\n" if begun
                         else "stopped; nothing erased\n")
    assert await world() == 0


async def test_a_question_that_is_ended_erases_nothing(world, capsys) -> None:
    def ended(_: str) -> str:
        signal.raise_signal(signal.SIGINT)
        raise AssertionError("the question went on")

    assert await world(asked=ended) == 1
    assert "nothing erased" in capsys.readouterr().out
    assert await world.count("messages") == 3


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
    for chat in ("chat-wedding.", "chat-wedding-2."):
        await bridge.enqueue(arrived(chat))
    # More than one page of them, taken by Nora or not.
    for number in range(600):
        await redis_client.xadd(stream, {"e": json.dumps(
            {"platform": "signal", "conversation_id": "chat-wedding.", "n": number})})
    await redis_client.xadd(stream, {"e": "not an envelope"})
    await ensure_group(redis_client, stream)
    await redis_client.xreadgroup(CONSUMER_GROUP, "nora", {stream: ">"}, count=300)

    def whose(platform: str, chat: str, at: int | None) -> bool:
        return (platform, chat) == ("signal", "chat-wedding.")

    assert await held_of_unit(redis_client, [stream], whose) == (601, 0)
    assert await forget_unit(redis_client, [stream], whose) == 601
    await bridge.enqueue(arrived("chat-wedding."))

    assert await held_of_unit(redis_client, [stream], whose) == (0, 0)
    assert await redis_client.xlen(stream) == 2
