"""Deduplicate by source before event alias so key rotation reuses the original stream entry and
receipt. Keep Lua semantics aligned across JavaScript and Go bridges."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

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


#: More waiting entries than this are not looked through: then nobody is told what is taken.
_MOST_PENDING = 10_000


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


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

    async def reached(self) -> tuple[str, frozenset[str]] | None:
        """The last entry Nora was given, and those of them she has not finished; None when that
        cannot be told. In this order, or one given in between would look finished."""
        groups = await self._client.xinfo_groups(self.stream)
        given = [_text(group["last-delivered-id"]) for group in groups
                 if _text(group["name"]) == CONSUMER_GROUP]
        if not given:
            return None
        waiting = await self._client.xpending_range(
            self.stream, CONSUMER_GROUP, min="-", max="+", count=_MOST_PENDING)
        if len(waiting) >= _MOST_PENDING:
            return None
        return given[0], frozenset(_text(one["message_id"]) for one in waiting)

    async def entries_of(self, source_keys: Sequence[str]) -> list[str | None]:
        """The entry each source was queued as, None for one the queue does not know."""
        found: list[str | None] = []
        for start in range(0, len(source_keys), 500):
            some = source_keys[start:start + 500]
            aliases = await self._get([src_key(self.stream, key) for key in some])
            entries = iter(await self._get(
                [dedupe_key(_text(alias)) for alias in aliases if alias is not None]))
            for alias in aliases:
                entry = None if alias is None else next(entries)
                found.append(None if entry is None else _text(entry))
        return found

    async def _get(self, keys: Sequence[str]) -> list[Any]:
        if not keys:
            return []
        pipe = self._client.pipeline(transaction=False)
        for key in keys:
            pipe.get(key)
        return list(await pipe.execute())


async def ensure_group(client: aioredis.Redis, stream: str, group: str = CONSUMER_GROUP) -> None:
    try:
        await client.xgroup_create(stream, group, id="0", mkstream=True)
    except aioredis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise
