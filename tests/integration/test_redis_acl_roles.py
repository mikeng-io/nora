"""Redis ACL roles — the `users.acl` lines docker-compose.yml's redis
entrypoint writes, exercised against a real server.

The compose lines are the artifact under test: they are parsed out of
docker-compose.yml and applied verbatim (generated passwords substituted for
the `$$ENV` placeholders) via `ACL SETUSER`, so an invalid modifier like the
`+xpending_range` that broke boot is a red here, and every grant is the one
the deployed process actually authenticates under. `secrets.token_urlsafe`
passwords are used throughout — the charset .env.example mandates — so URL
userinfo and ACL `>`-syntax parsing are exercised together.
"""
from __future__ import annotations

import dataclasses
import re
import secrets
from pathlib import Path

import pytest
import redis.asyncio as aioredis
from testcontainers.redis import RedisContainer

from nora.platform.bridge.envelope import Envelope
from scripts.ci_images import image_for_ci

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"

ROLE_VARS = {
    "nq-producer": "NORA_REDIS_PRODUCER_PASSWORD",
    "nq-consumer": "NORA_REDIS_CONSUMER_PASSWORD",
    "nq-inspector": "NORA_REDIS_INSPECTOR_PASSWORD",
}
#: Whoever runs Nora gives it a password only while a unit is erased.
ERASER_VARS = {"nq-eraser": "NORA_REDIS_ERASER_PASSWORD"}


#: Nobody logs in as it; Redis loads its own file with its rights.
DEFAULT_USER = "'user default off ~* &* +@all'"


def _env(event_id: str, *, account: str, conv: str, source: str) -> Envelope:
    return Envelope(
        platform="signal", account_key=account, kind="message",
        source_key=source, event_id=event_id, conversation_id=conv,
        conversation_type="group", sender_id="+1001", sender_name=None,
        sent_ms=1, received_ms=1, queued_ms=1, time_quality="upstream",
        message={"id": event_id, "body": "hello"})


def _acl_lines() -> dict[str, str]:
    """`user <name> on >$$VAR <grants>` lines from the redis entrypoint —
    returned with a GENERATED password substituted for the `$$VAR`."""
    text = COMPOSE.read_text()
    out = {}
    for name, var in (ROLE_VARS | ERASER_VARS).items():
        m = re.search(rf'"user {name} on >\$\${var} ([^"]+)"', text)
        assert m, f"no `user {name}` ACL line in docker-compose.yml"
        out[name] = f"{name} on >{secrets.token_urlsafe(32)} {m.group(1)}"
    assert DEFAULT_USER in text, "default user must be OFF"
    return out


def test_entrypoint_refuses_unsafe_password_charset():
    """Role passwords land in `redis://user:pass@` URLs and ACL `>`-fields:
    anything outside `[A-Za-z0-9_-]` (the token_urlsafe charset .env.example
    mandates) must refuse at the entrypoint BEFORE the acl file renders —
    never a silently corrupted ACL or unparseable URL."""
    text = COMPOSE.read_text()
    guard = text.index("*[!A-Za-z0-9_-]*")
    render = text.index("> /run/acl/users.acl")
    for var in ROLE_VARS.values():
        assert f'case "${var}"' in text, f"no charset guard for {var}"
    # Told apart from the others, it is not put into the container's own arguments.
    assert 'case "$$NORA_REDIS_ERASER_PASSWORD"' in text
    assert guard < render, "charset guard must precede the ACL file render"


@pytest.fixture(scope="module")
def acl_redis():
    """Disposable Redis with the real compose ACLs loaded."""
    with RedisContainer(image_for_ci("redis:7.4-alpine")) as c:
        def cli(*a):
            return c.exec(["redis-cli", *[str(x) for x in a]])
        creds = {}
        for name, spec in _acl_lines().items():
            tokens = spec.split()
            pw = tokens[2].removeprefix(">")
            creds[name] = pw
            rc, out = cli("ACL", "SETUSER", *tokens)
            assert rc == 0, f"compose ACL line for {name} rejected: {out}"
        # LAST: `default off` ends unauthenticated access — any earlier and
        # the management connection itself is locked out. Boot order in the
        # aclfile has no such constraint.
        rc, out = cli("ACL", "SETUSER", "default", "off")
        assert rc == 0, out
        host = c.get_container_host_ip()
        port = c.get_exposed_port(6379)
        yield {n: f"redis://{n}:{pw}@{host}:{port}/0" for n, pw in creds.items()}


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
           for name, url in acl_redis.items()}
    assert may == {"nq-producer": False, "nq-consumer": False, "nq-inspector": False,
                   "nq-eraser": True}
    assert await _probe(acl_redis["nq-eraser"], clear) == (1, (0, 0))
    assert await _probe(acl_redis["nq-eraser"], reach_further) == [True] * 4


async def test_what_the_bridges_put_there_is_there_after_a_restart():
    """Their script writes an entry with its two keys as one transaction, and Redis drops one at
    its start that the default user could not have done."""
    from nora.platform.bridge.queue import StreamProducer

    stream = "nq:in:signal:acl5"
    with RedisContainer(image_for_ci("redis:7.4-alpine")).with_command(
        "redis-server --appendonly yes --appendfsync always --enable-debug-command yes",
    ) as c:
        spec = _acl_lines()["nq-producer"].split()
        assert c.exec(["redis-cli", "ACL", "SETUSER", *spec])[0] == 0
        assert c.exec(["redis-cli", "ACL", "SETUSER", "restarts", "on", ">x", "+@all"])[0] == 0
        assert c.exec(["redis-cli", "ACL", "SETUSER", "default", "reset",
                       *DEFAULT_USER.strip("'").split()[2:]])[0] == 0
        url = (f"redis://nq-producer:{spec[2].removeprefix('>')}@{c.get_container_host_ip()}:"
               f"{c.get_exposed_port(6379)}/0")

        async def hand_over(client):
            return await StreamProducer(client, stream).enqueue(
                _env("v1:fff", account="acl5", conv="room-5", source="src-5"))

        first = await _probe(url, hand_over)
        code, said = c.exec(["redis-cli", "--user", "restarts", "--pass", "x", "DEBUG", "LOADAOF"])
        assert code == 0 and b"OK" in said, said
        # It is not taken for a new arrival.
        assert await _probe(url, hand_over) == first


async def test_default_user_is_off(acl_redis):
    url = acl_redis["nq-producer"]
    anon = aioredis.from_url(re.sub(r"nq-producer:[^@]+@", "default:x@",
                                   url))
    try:
        with pytest.raises(aioredis.AuthenticationError):
            await anon.ping()
    finally:
        await anon.aclose()
