"""Deduplicate by source before event alias so key rotation reuses the original stream entry and
receipt. Keep Lua semantics aligned across JavaScript and Go bridges."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import AuthenticationError, NoPermissionError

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


#: Whose an arrival is, by its platform, its room and when it came: true for what is to go, None
#: where nobody can tell.
Whose = Callable[[str, str, int | None], bool | None]


async def _entries_of(
    client: aioredis.Redis, streams: Iterable[str], whose: Whose,
) -> AsyncIterator[tuple[str, list[Any], int]]:
    """The entries that are to go, page by page, and how many more nobody can tell."""
    for stream in streams:
        after = "-"
        while page := await client.xrange(stream, min=after, count=500):
            found, unsure = [], 0
            for entry_id, fields in page:
                try:
                    said = json.loads((fields or {}).get(b"e") or (fields or {}).get("e") or "")
                    came = said.get("received_ms")
                    its = whose(said["platform"], said["conversation_id"],
                                came if isinstance(came, int) else None)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # it is set aside unread, and names no room
                if its:
                    found.append(entry_id)
                unsure += its is None
            yield stream, found, unsure
            last = page[-1][0]
            after = f"({last.decode() if isinstance(last, bytes) else last}"


async def held_of_unit(
    client: aioredis.Redis, streams: Iterable[str], whose: Whose,
) -> tuple[int, int]:
    """How many entries the streams hold that are to go, taken or not, and how many nobody can
    tell."""
    held = unsure = 0
    async for _, found, others in _entries_of(client, streams, whose):
        held, unsure = held + len(found), unsure + others
    return held, unsure


async def may_forget(client: aioredis.Redis, streams: Iterable[str]) -> bool:
    """Whether this login may read the streams and delete from them. It deletes nothing."""
    try:
        for stream in streams:
            await client.xrange(stream, count=1)
            await client.xdel(stream, "0-0")
    except (NoPermissionError, AuthenticationError):
        return False
    return True


async def forget_unit(client: aioredis.Redis, streams: Iterable[str], whose: Whose) -> int:
    """Delete them. The key that says each arrived stays, with the platform's ids and no text, so
    that a bridge which sends its journal again brings none of them back."""
    gone = 0
    async for stream, found, _ in _entries_of(client, streams, whose):
        if found:
            gone += int(await client.xdel(stream, *found))
    return gone
