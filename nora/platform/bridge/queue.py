"""Deduplicate by source before event alias so key rotation reuses the original stream entry and
receipt. Keep Lua semantics aligned across JavaScript and Go bridges."""

from __future__ import annotations

import json
import os

import redis.asyncio as aioredis

from .envelope import Envelope

# Keys carry stream, source mapping, dedupe prefix and alias key. Arguments carry envelope JSON and
# event ID. Return the original alias so actions remain stable across rotation.
ENQUEUE_LUA = """
local orig = redis.call('GET', KEYS[2])
if orig then
    local prior = redis.call('GET', KEYS[3] .. orig)
    if prior then return {prior, orig} end
end
local prior = redis.call('GET', KEYS[4])
if prior then
    redis.call('SET', KEYS[2], ARGV[2])
    return {prior, ARGV[2]}
end
local id = redis.call('XADD', KEYS[1], '*', 'e', ARGV[1])
redis.call('SET', KEYS[4], id)
redis.call('SET', KEYS[2], ARGV[2])
return {id, ARGV[2]}
""".strip()

CONSUMER_GROUP = "nora-v1"


def queue_prefix() -> str:
    """What every key of this Nora begins with. Redis refuses her any other, so two agents on one
    server keep apart."""
    return os.environ.get("NORA_QUEUE_PREFIX") or "nq:"


def stream_name(platform: str, account_key: str) -> str:
    return f"{queue_prefix()}in:{platform}:{account_key}"


def dedupe_key(event_id: str) -> str:
    return f"{queue_prefix()}dedupe:{event_id}"


def src_key(stream: str, source_key: str) -> str:
    """The rotation-stable dedupe lookup — plaintext source identity is private
    but already travels inside the stream entry, so a mapping key adds nothing
    to the exposure envelope."""
    return f"{queue_prefix()}src:{stream}:{source_key}"


class StreamProducer:
    """Journaled, deduplicated enqueue. Bridges hold one per account stream."""

    def __init__(self, client: aioredis.Redis, stream: str) -> None:
        self._client = client
        self.stream = stream
        self._script = client.register_script(ENQUEUE_LUA)

    async def enqueue(self, envelope: Envelope) -> tuple[str, str]:
        """Return the original stream and canonical event IDs even on replay with a rotated
        alias. Key downstream effects on the returned id, never `envelope.event_id`."""
        payload = json.dumps(envelope.to_fields(), separators=(",", ":"))
        result = await self._script(
            keys=[
                self.stream,
                src_key(self.stream, envelope.source_key),
                dedupe_key(""),
                dedupe_key(envelope.event_id),
            ],
            args=[payload, envelope.event_id],
        )
        sid, canonical = result
        return (
            sid.decode() if isinstance(sid, bytes) else sid,
            canonical.decode() if isinstance(canonical, bytes) else canonical,
        )


async def ensure_group(client: aioredis.Redis, stream: str, group: str = CONSUMER_GROUP) -> None:
    try:
        await client.xgroup_create(stream, group, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise
