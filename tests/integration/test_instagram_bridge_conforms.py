"""The Instagram bridge held to the suite every server of Nora's API is held to, as the program it
is: killed in the middle of an effect and started again over the database and the files it keeps."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import signal
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa

from nora.domain.self_presence import transport_state
from nora.infra.social.write_backend import InstagramSessionWriteBackend
from nora.infra.sql.schema import MESSAGES
from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.contract import KIND_NAMES
from nora.platform.bridge.serving import RECOGNISER_ENV
from scripts.api_contract import read_part
from tests.bridge_worlds import FOREIGN, GOOD, NARROW, OTHER, OTHERWISE, act
from tests.instagram_world import ROOM, SENDER, InstagramWorld, build
from tests.web.api_conformance import File, Narrow, Sample, Server, examine, said

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(bool(os.environ.get("CI")) and not os.environ.get("NORA_TEST_GO"),
                       reason="the `go` job runs it, where Go's build is kept"),
    pytest.mark.skipif(shutil.which("go") is None, reason="needs Go, to build the bridge"),
]

STREAM = "nq:in:instagram:acct-1"


@pytest.fixture(scope="module")
def program(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build(tmp_path_factory.mktemp("instagram-bridge"))


@pytest.fixture
async def world(program: Path, clean_pg_url: str, tmp_path: Path, redis_client: Any,
                ) -> AsyncIterator[InstagramWorld]:
    told = redis_client.connection_pool.connection_kwargs
    await redis_client.delete(STREAM)
    async with InstagramWorld(clean_pg_url, tmp_path, program,
                              f"redis://{told['host']}:{told['port']}/{told.get('db', 0)}") as one:
        yield one


def _admits(world: InstagramWorld) -> None:
    """The list of allowed rooms, as the publisher writes it."""
    (world.kept / "instagram.json").write_text(json.dumps({
        "revision": 1, "generated_ms": int(time.time() * 1000), "enabled": True,
        "account_key": "acct-1", "rooms": [ROOM], "dm_allowed_senders": [], "self_aliases": [],
        "deterministic_triggers": [], "receipt_emoji": None, "room_receipt_senders": {}}))


def _nora(credential: str = GOOD) -> aiohttp.ClientSession:
    return aiohttp.ClientSession(headers={"Authorization": f"Bearer {credential}"})


async def test_the_bridge_keeps_every_rule_of_the_one_api(world: InstagramWorld) -> None:
    address, picture = await world.start(), File(str(uuid4()), b"the bytes of a picture")
    digest = base64.b64encode(hashlib.sha256(picture.content).digest()).decode()
    async with _nora() as nora, nora.put(
            f"{address}/v1/platform/blobs/{picture.key}", data=picture.content,
            headers={"Content-Digest": f"sha-256=:{digest}:"}) as held:
        assert held.status == 200, await held.text()

    async def _effects() -> int:
        return world.outside.effects

    async def _lose() -> None:
        world.outside.loses_next = True

    async def _break() -> None:
        world.outside.breaks_next = True

    def _sample(kind: str) -> Sample:
        about = {} if kind != "react" else {"subject": "mid.$theirs", "account": SENDER}
        return Sample(lambda: act(kind, "instagram", world.line, **about),
                      lambda body: {**body, **OTHERWISE[kind]})

    report = await examine(Server(
        address=address, document=read_part("instagram-bridge"), credentials={"service": GOOD},
        other=OTHER, foreign=FOREIGN,
        operations={f"platform.{kind}": _sample(kind) for kind in KIND_NAMES},
        queries={"platform.rooms": {"room": ROOM}, "platform.members": {"room": ROOM},
                 "platform.activity": {"kind": "online", "people": [SENDER]}},
        narrow=Narrow(NARROW, frozenset({"platform.own-accounts", "platform.rooms"})),
        files={"platform": picture}, effects=_effects, restart=world.start,
        lose_the_next_answer=_lose, break_the_next_answer=_break))

    print(world.log.read_text()[-4000:])
    assert (said(report), report.unchecked) == ([], [])


async def test_what_arrives_is_captured_once_while_nobody_can_ask(
    world: InstagramWorld, redis_client: Any,
) -> None:
    """Without the credential the bridge is not ready and answers nobody, and loses no message. A
    message Instagram repeats after a restart is not handed over twice."""
    world.settings = {RECOGNISER_ENV: ""}
    _admits(world)
    world.arrive("first", "a message")
    address = await world.start()
    async with _nora() as nora:
        async with nora.get(f"{address}/live") as live, nora.get(f"{address}/ready") as ready:
            assert (live.status, ready.status) == (200, 503)
            assert RECOGNISER_ENV in (await ready.json())["reason"]
        async with nora.get(f"{address}/v1/platform/own-accounts") as told, nora.post(
                f"{address}/v1/platform/operations",
                json=act("send", "instagram", world.line)) as done:
            assert (told.status, done.status) == (401, 401)
    await _until(redis_client, 1)
    assert world.outside.effects == 0

    world.settings = {}
    address = await world.start()
    world.arrive("second", "another message")
    await _until(redis_client, 2)
    async with _nora() as nora, nora.get(f"{address}/ready") as ready:
        assert ready.status == 200
    entries = await redis_client.xrange(STREAM)
    texts = [text for text in ("a message", "another message")
             if sum(json.dumps(text) in str(entry) for entry in entries) == 1]
    assert (len(entries), texts) == (2, ["a message", "another message"])
    assert "a message" not in world.log.read_text()


@pytest.mark.parametrize("torn", ['99 deadbeef {"type', '99 deadbeef {"type":"event"}\n'],
                         ids=["half a line", "a whole line that is wrong"])
async def test_a_journal_that_breaks_is_told_until_it_is_mended_and_costs_no_message(
    world: InstagramWorld, redis_client: Any, torn: str,
) -> None:
    """At a start and while the connection stays, over a volume that turned read-only."""
    _admits(world)
    journal = world.kept / "journal" / "instagram.jsonl"

    async def _becomes(address: str, state: str) -> None:
        nora = BridgeAdapter("instagram", BridgeEndpoint(address, GOOD))
        try:
            async with asyncio.timeout(10):
                while transport_state(await nora.health()) != state:  # noqa: ASYNC110 — nobody tells
                    await asyncio.sleep(0.05)
        finally:
            await nora.close()

    def _breaks() -> None:
        with journal.open("a") as file:
            file.write(torn)
        journal.chmod(0o444)

    address = await world.start()
    await _becomes(address, "up")
    world.arrive("one", "message one")
    await _until(redis_client, 1)
    await world._end_bridge()
    _breaks()
    address = await world.start()
    await _becomes(address, "needs_a_person")
    journal.chmod(0o644)
    await _becomes(address, "up")
    world.arrive("two", "message two")
    await _until(redis_client, 2)
    _breaks()
    world.arrive("three", "message three")
    await _becomes(address, "needs_a_person")
    await _until(redis_client, 3)
    journal.chmod(0o644)
    await _becomes(address, "up")
    address = await world.start()
    world.arrive("four", "message four")
    await _until(redis_client, 4)
    await _becomes(address, "up")
    entries = [str(fields) for _, fields in await redis_client.xrange(STREAM)]
    assert [n for entry in entries for n in ("one", "two", "three", "four")
            if f"message {n}" in entry] == ["one", "two", "three", "four"]


async def test_a_bridge_that_is_asked_to_stop_ends_what_it_does_and_keeps_what_it_was_given(
    world: InstagramWorld, redis_client: Any,
) -> None:
    """The collector is away, which must not hold the end either."""
    _admits(world)
    world.settings["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://127.0.0.1:1"
    address = await world.start()
    assert world.process is not None
    async with _nora() as nora:
        world.outside.effects, world.outside.loses_next = 0, True
        sending = asyncio.create_task(nora.post(
            f"{address}/v1/platform/operations", json=act("send", "instagram", world.line)))
        async with asyncio.timeout(5):
            while not world.outside.effects:  # noqa: ASYNC110 — another process tells nobody
                await asyncio.sleep(0.02)
        world.process.terminate()
        await asyncio.sleep(0.3)
        world.arrive("last", "while it ends")
        await _until(redis_client, 1)
        assert world.process.poll() is None
        world.outside.ended.set()
        assert (await (await sending).json())["payload"]["outcome"] == "complete"
    assert await asyncio.to_thread(world.process.wait, 9) == 0
    said = [str(fields) for _, fields in await redis_client.xrange(STREAM)]
    assert len(said) == 1 and "while it ends" in said[0]


@pytest.mark.parametrize("twice", [False, True], ids=["by its own limit", "by a second signal"])
async def test_an_end_that_hangs_is_given_up(world: InstagramWorld, twice: bool) -> None:
    """A volume that never answers holds the reader of the list of rooms for ever."""
    _admits(world)
    await world.start()
    assert world.process is not None
    (world.kept / "instagram.json").unlink()
    os.mkfifo(world.kept / "instagram.json")
    async with asyncio.timeout(20):
        while (held := _writes_to(world.kept / "instagram.json")) is None:  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        world.process.terminate()
        while "shutting down" not in world.log.read_text():  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    if twice:
        world.process.terminate()
    ended = await asyncio.to_thread(world.process.wait, 9)
    os.close(held)
    assert ended == (-signal.SIGTERM if twice else 1)


def _writes_to(pipe: Path) -> int | None:
    """An open end of `pipe`, which nothing is written to; None while nobody reads it."""
    try:
        return os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return None


async def test_a_message_of_another_room_is_refused_before_anything_is_sent(
    world: InstagramWorld,
) -> None:
    """The room is Nora's own record of it, in the schema she has."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(MESSAGES), [
            {"platform": "instagram", "conversation_id": room, "conversation_type": "group",
             "sender_id": SENDER, "ts": 1, "body": "b", "platform_message_id": name}
            for room, name in ((ROOM, "mid.$here"), ("100000000000099", "mid.$there"))])
    address = await world.start()
    became = {}
    async with _nora() as nora:
        for name in ("mid.$here", "mid.$there", "mid.$nowhere"):
            about = {"subject": name, "account": SENDER}
            quote = {"id": name, "account": SENDER, "sent_at": "2026-12-24T10:00:00Z"}
            for body in (act("react", "instagram", world.line, **about),
                         act("send", "instagram", world.line, quote=quote)):
                before = world.outside.effects
                async with nora.post(f"{address}/v1/platform/operations", json=body) as done:
                    item = (await done.json())["payload"]
                became[name, body["kind"]] = (
                    item["outcome"], item["reason"], world.outside.effects - before)
    went, refused = ("complete", None, 1), ("rejected", "other_room", 0)
    assert became == {(name, kind): refused if name == "mid.$there" else went
                      for name in ("mid.$here", "mid.$there", "mid.$nowhere")
                      for kind in ("react", "send")}


async def test_a_lost_socket_comes_back_by_itself_and_a_lost_sign_in_does_not(
    world: InstagramWorld,
) -> None:
    _admits(world)
    nora = BridgeAdapter("instagram", BridgeEndpoint(await world.start(), GOOD))

    async def _becomes(state: str) -> None:
        async with asyncio.timeout(10):
            while transport_state(await nora.health()) != state:  # noqa: ASYNC110 — nobody tells
                await asyncio.sleep(0.05)

    try:
        await _becomes("up")
        for what, state in (("lost", "reconnecting"), ("back", "up"),
                            ("signed out", "needs_a_person")):
            world.session(what)
            await _becomes(state)
    finally:
        await nora.close()


@pytest.mark.parametrize(
    "name", ["NORA_BRIDGE_API_TOKEN", "NORA_BRIDGE_TOKEN", "NORA_INSTAGRAM_WRITE_TOKEN"])
async def test_a_credential_that_would_open_two_doors_is_refused(
    world: InstagramWorld, name: str,
) -> None:
    world.settings = {name: GOOD}
    with pytest.raises(AssertionError):
        await world.start()
    log = world.log.read_text()
    assert name in log and GOOD not in log


async def test_a_like_and_an_unlike_reach_it_with_the_credential_of_their_own(
    world: InstagramWorld,
) -> None:
    """What the write bridge calls it with is the social writes' own bearer. Neither the shared one
    nor Nora's own credential opens them, and theirs opens nothing else."""
    likes, shared = "generated-likes", "generated-shared"
    world.settings = {
        "NORA_INSTAGRAM_WRITE_TOKEN": likes, "NORA_BRIDGE_API_TOKEN": shared,
        "INSTAGRAM_LIKE_DOC_ID": "91", "INSTAGRAM_UNLIKE_DOC_ID": "92"}
    address = await world.start()

    async def _does(operation: str, credential: str) -> tuple[bool, str]:
        did = await InstagramSessionWriteBackend(base_url=address, auth_token=credential).perform(
            network="instagram", account="primary", operation=operation,
            canonical_target_id="post:ABC123")
        return did.ok, did.code

    assert await _does("media_like", shared) == (False, "unsupported")  # it is served no write
    for other in (GOOD, NARROW):
        assert await _does("media_like", other) == (False, "auth_failed")
    assert world.happened == []
    assert (await _does("media_like", likes))[0] and (await _does("media_unlike", likes))[0]
    assert [one["said"]["document"] for one in world.happened] == ["91", "92"]
    async with _nora(likes) as writer, writer.get(f"{address}/v1/platform/own-accounts") as said:
        assert said.status == 401


async def _until(redis_client: Any, count: int) -> None:
    async with asyncio.timeout(10):
        while await redis_client.xlen(STREAM) < count:  # noqa: ASYNC110 — Redis tells nobody
            await asyncio.sleep(0.05)
