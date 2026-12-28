"""The queue's Redis as docker-compose.yml starts it: its ACL roles, and what it keeps.

The image, the entrypoint and the environment are the compose service's own, with
`secrets.token_urlsafe` passwords in place of the ones from `.env`, so an ACL line Redis refuses
stops the server here as it would on a host."""
from __future__ import annotations

import dataclasses
import re
import secrets
from pathlib import Path

import pytest
import redis.asyncio as aioredis
import yaml
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from nora.platform.bridge.envelope import Envelope
from scripts.ci_images import image_for_ci

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"

ROLE_VARS = {
    "nq-producer": "NORA_REDIS_PRODUCER_PASSWORD",
    "nq-consumer": "NORA_REDIS_CONSUMER_PASSWORD",
    "nq-inspector": "NORA_REDIS_INSPECTOR_PASSWORD",
    # Whoever runs Nora gives it a password only while a unit is erased.
    "nq-eraser": "NORA_REDIS_ERASER_PASSWORD",
}


def _env(event_id: str, *, account: str, conv: str, source: str) -> Envelope:
    return Envelope(
        platform="signal", account_key=account, kind="message",
        source_key=source, event_id=event_id, conversation_id=conv,
        conversation_type="group", sender_id="+1001", sender_name=None,
        sent_ms=1, received_ms=1, queued_ms=1, time_quality="upstream",
        message={"id": event_id, "body": "hello"})


READY = "Ready to accept connections"


def _until_started(container: DockerContainer, starts: int) -> None:
    """LogMessageWaitStrategy ignores its `times`, and finds the start before a restart."""
    seen = 0
    for line in container.get_wrapped_container().logs(stream=True, follow=True):
        seen += line.count(READY.encode())
        if seen == starts:
            return
    raise AssertionError(f"Redis ended before its start number {starts}")


def _compose_redis(passwords: dict[str, str], **kwargs) -> DockerContainer:
    service = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["redis"]
    [acl_directory] = service["tmpfs"]
    # As Compose reads it: no agent beside the first, the eraser there, and `$$` for the shell's own
    # `$`.
    start = [re.sub(r"\$\{NORA_REDIS_ERASER_PASSWORD:\+(.*?&&)\}", r"\1", re.sub(
        r"\$\{NORA_ADDED_AGENTS:\+.*?; \} &&\}", "", part)).replace("$$", "$")
             for part in service["entrypoint"]]
    return (DockerContainer(image_for_ci(service["image"]))
            .with_exposed_ports(6379).waiting_for(LogMessageWaitStrategy(READY)).with_tmpfs_mount(acl_directory)
            .with_envs(**{ROLE_VARS[name]: pw for name, pw in passwords.items()})
            .with_kwargs(entrypoint=start, **kwargs))


def _urls(container: DockerContainer, passwords: dict[str, str]) -> dict[str, str]:
    at = f"{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"
    return {"nobody": f"redis://{at}",
            **{name: f"redis://{name}:{pw}@{at}" for name, pw in passwords.items()}}


def test_entrypoint_refuses_unsafe_password_charset():
    """Role passwords land in `redis://user:pass@` URLs and ACL `>`-fields:
    anything outside `[A-Za-z0-9_-]` (the token_urlsafe charset .env.example
    mandates) must refuse at the entrypoint BEFORE the acl file renders —
    never a silently corrupted ACL or unparseable URL."""
    text = COMPOSE.read_text()
    guard = text.index("*[!A-Za-z0-9_-]*")
    render = text.index("> /run/acl/users.acl")
    for var in ROLE_VARS.values():
        assert re.search(rf'case "\$+{var}"', text), f"no charset guard for {var}"
    # The one that is there for a while only is not put into the container's own arguments.
    assert 'case "$$NORA_REDIS_ERASER_PASSWORD"' in text
    assert guard < render, "charset guard must precede the ACL file render"


@pytest.fixture(scope="module")
def passwords() -> dict[str, str]:
    return {name: secrets.token_urlsafe(32) for name in ROLE_VARS}


@pytest.fixture(scope="module")
def acl_redis(passwords):
    with _compose_redis(passwords) as container:
        yield _urls(container, passwords)


async def _probe(url: str, fn):
    client = aioredis.from_url(url)
    try:
        return await fn(client)
    finally:
        await client.aclose()


async def test_producer_cold_script_enqueue(acl_redis):
    """The real StreamProducer's first call: EVALSHA → NOSCRIPT → SCRIPT
    LOAD → EVALSHA, plus the GET/SET/XADD the Lua runs under this user.
    A replay under a rotated event_id returns the ORIGINAL stream id."""
    from nora.platform.bridge.queue import StreamProducer

    async def run(client):
        producer = StreamProducer(client, "nq:in:signal:acl1")
        env = _env("v1:aaa", account="acl1", conv="room-1", source="src-1")
        sid1, canon1 = await producer.enqueue(env)
        sid2, canon2 = await producer.enqueue(
            dataclasses.replace(env, event_id="v2:rot"))
        return sid1, canon1, sid2, canon2

    sid1, canon1, sid2, canon2 = await _probe(acl_redis["nq-producer"], run)
    assert sid1 == sid2 and canon1 == canon2 == "v1:aaa"


async def test_producer_ensure_group_and_denied_rights(acl_redis):
    """IG's startup EnsureGroup must work under the producer role; the same
    role must NOT ack, read outside nq:*, or touch server config."""
    from nora.platform.bridge.queue import ensure_group

    async def run(client):
        await ensure_group(client, "nq:in:signal:acl1")
        # group was created under the producer's own rights — xinfo_groups
        # is not its business: consumers inspect, producers write.
        denied = []
        for coro in (
            client.xack("nq:in:signal:acl1", "nora-v1", "0-0"),
            client.xinfo_groups("nq:in:signal:acl1"),
            client.get("some:other:key"),
            client.set("nq:in:signal:acl1:aux", "x"),
            client.config_get("maxmemory"),
        ):
            try:
                await coro
                denied.append("ALLOWED")
            except aioredis.ResponseError:
                denied.append("DENIED")
        return denied

    results = await _probe(acl_redis["nq-producer"], run)
    # xack + xinfo_groups are command denials; the non-nq GET is a key denial;
    # the nq:* SET and CONFIG GET are the two surprises worth pinning: SET
    # inside the namespace IS allowed (the dedupe Lua needs it) — a write
    # outside stream semantics, documented as the role's own keys' scope.
    assert results == ["DENIED", "DENIED", "DENIED", "ALLOWED", "DENIED"]


async def test_consumer_claim_ack_inspect_and_denied_write(acl_redis):
    """The app's full read path under nq-consumer: group create (reader wins
    the race), XREADGROUP, XACK, XAUTOCLAIM, plus the QueueInspector reads
    (XINFO GROUPS, XRANGE, XPENDING both forms, TIME). XADD stays denied —
    the consumer never writes."""
    from nora.platform.bridge.inspection import QueueInspector
    from nora.platform.bridge.queue import ensure_group

    async def seed(client):  # producer seeds one entry
        from nora.platform.bridge.queue import StreamProducer
        await StreamProducer(client, "nq:in:signal:acl2").enqueue(
            _env("v1:ccc", account="acl2", conv="room-2", source="src-2"))

    await _probe(acl_redis["nq-producer"], seed)

    async def run(client):
        stream = "nq:in:signal:acl2"
        await ensure_group(client, stream)
        batch = await client.xreadgroup("nora-v1", "reader-1",
                                        {stream: ">"}, count=10)
        entries = batch[0][1] if batch else []
        assert entries, "consumer must read the producer's entry"
        sid = entries[0][0]
        sid = sid.decode() if isinstance(sid, bytes) else sid
        await client.xack(stream, "nora-v1", sid)
        claimed = await client.xautoclaim(stream, "nora-v1", "reader-2",
                                          min_idle_time=0, start_id="0-0")
        snap = await QueueInspector(client).inspect([stream],
                                                    platform="signal")
        denied = []
        for coro in (client.xadd(stream, {"e": "{}"}),
                     client.set("nq:anything", "x")):
            try:
                await coro
                denied.append("ALLOWED")
            except aioredis.ResponseError:
                denied.append("DENIED")
        return entries, claimed, snap, denied

    _entries, claimed, snap, denied = await _probe(acl_redis["nq-consumer"], run)
    assert claimed is not None
    assert snap.status in ("ok", "nothing_found")
    assert denied == ["DENIED", "DENIED"]


async def test_inspector_read_only(acl_redis):
    async def seed(client):
        from nora.platform.bridge.queue import StreamProducer
        await StreamProducer(client, "nq:in:signal:acl3").enqueue(
            _env("v1:ddd", account="acl3", conv="room-3", source="src-3"))

    await _probe(acl_redis["nq-producer"], seed)

    async def run(client):
        stream = "nq:in:signal:acl3"
        await client.xrange(stream, min="-", max="+", count=5)
        await client.xlen(stream)
        denied = []
        for coro in (client.xadd(stream, {"e": "{}"}),
                     client.eval("return 1", 0)):
            try:
                await coro
                denied.append("ALLOWED")
            except aioredis.ResponseError:
                denied.append("DENIED")
        return denied

    assert await _probe(acl_redis["nq-inspector"], run) == ["DENIED", "DENIED"]


async def test_only_the_eraser_clears_the_arrivals_of_an_erased_unit(acl_redis):
    """Whoever runs her has that user, and no process of hers: it reads and deletes arrivals."""
    from nora.platform.bridge.queue import (
        StreamProducer,
        forget_unit,
        held_of_unit,
        may_forget,
    )

    stream = "nq:in:signal:acl4"

    async def seed(client):
        await StreamProducer(client, stream).enqueue(
            _env("v1:eee", account="acl4", conv="room-4", source="src-4"))

    def whose(platform, chat, at):
        return chat == "room-4"

    async def clear(client):
        return await forget_unit(client, [stream], whose), await held_of_unit(
            client, [stream], whose)

    async def reach_further(client):
        denied = []
        for call in (client.get("nq:dedupe:v1:eee"), client.xadd(stream, {"e": "{}"}),
                     client.xrange("elsewhere"), client.delete(stream)):
            with pytest.raises(aioredis.ResponseError, match=r"(?i)permission"):
                await call
            denied.append(True)
        return denied

    await _probe(acl_redis["nq-producer"], seed)
    may = {name: await _probe(url, lambda client: may_forget(client, [stream]))
           for name, url in acl_redis.items() if name != "nobody"}
    assert may == {"nq-producer": False, "nq-consumer": False, "nq-inspector": False,
                   "nq-eraser": True}
    assert await _probe(acl_redis["nq-eraser"], clear) == (1, (0, 0))
    assert await _probe(acl_redis["nq-eraser"], reach_further) == [True] * 4


async def test_nobody_signs_in_as_default_and_without_a_login_nothing_is_allowed(acl_redis):
    async def answers(client):
        said = []
        for command in (("AUTH", "default", ""), ("AUTH", "default", "x"), ("AUTH", ""),
                        ("PING",), ("XLEN", "nq:in:signal:acl1"), ("CONFIG", "GET", "*"),
                        ("ACL", "LIST"), ("EVAL", "return 1", "0")):
            try:
                said.append((command, await client.execute_command(*command)))
            except aioredis.RedisError as refused:
                said.append(type(refused).__name__)
        return said

    assert await _probe(acl_redis["nobody"], answers) == ["AuthenticationError"] * 8
    assert await _probe(acl_redis["nq-inspector"], lambda client: client.ping())


async def test_what_waits_and_its_duplicate_marks_survive_every_new_start(passwords):
    """Redis loads its file as `default`, so without rights there it refuses what a script wrote."""
    from nora.platform.bridge.queue import StreamProducer, dedupe_key, ensure_group, src_key

    stream = "nq:in:signal:kept"
    events = [_env(f"v1:kept-{n}", account="kept", conv="room-5", source=f"src-{n}")
              for n in range(3)]

    async def hand_over(client):
        return [await StreamProducer(client, stream).enqueue(event) for event in events]

    async def take_two(client):
        await ensure_group(client, stream)
        [[_, taken]] = await client.xreadgroup("nora-v1", "reader-1", {stream: ">"}, count=2)
        await client.xack(stream, "nora-v1", taken[0][0])

    async def held(client):
        [group] = await client.xinfo_groups(stream)
        return (
            await client.xrange(stream),
            [entry["message_id"] for entry in
             await client.xpending_range(stream, "nora-v1", "-", "+", 10)],
            group["last-delivered-id"],
            [await client.get(key) for event in events
             for key in (dedupe_key(event.event_id), src_key(stream, event.source_key))])

    with _compose_redis(passwords) as first:
        handed = await _probe(_urls(first, passwords)["nq-producer"], hand_over)
        await _probe(_urls(first, passwords)["nq-consumer"], take_two)
        before = await _probe(_urls(first, passwords)["nq-inspector"], held)
        ids = [sid.encode() for sid, _ in handed]
        assert ([sid for sid, _ in before[0]], before[1], before[2]) == (ids, [ids[1]], ids[1])
        assert None not in before[3]

        first.get_wrapped_container().restart()
        _until_started(first, starts=2)
        assert await _probe(_urls(first, passwords)["nq-inspector"], held) == before

        first.get_wrapped_container().stop()
        with _compose_redis(
                passwords, volumes_from=[first.get_wrapped_container().id]) as made_again:
            urls = _urls(made_again, passwords)
            assert await _probe(urls["nq-inspector"], held) == before
            assert await _probe(urls["nq-producer"], hand_over) == handed
