"""Match intentional tags outside code and debounce by conversation."""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Callable, Coroutine, Hashable
from typing import Any, Protocol

log = logging.getLogger("nora.tag")

# Zero-width and bidi-control characters used to smuggle a trigger past a naive match.
_INVISIBLE = dict.fromkeys(
    [*range(0x200B, 0x2010), *range(0x202A, 0x202F), 0x2060, 0xFEFF], None
)

_FENCED = re.compile(r"```.*?```|```.*\Z", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`]*`")
_WORD = re.compile(r"[0-9A-Za-z_]")


def normalize(body: str) -> str:
    """NFKC, then drop zero-width and bidi-control characters."""
    return unicodedata.normalize("NFKC", body).translate(_INVISIBLE)


def strip_code_spans(body: str) -> str:
    """Remove fenced blocks then inline spans. Unclosed fences eat the tail."""
    return _INLINE_CODE.sub(" ", _FENCED.sub(" ", body))


def is_tagged(body: str, trigger: str) -> bool:
    if not body or not trigger:
        return False
    text = strip_code_spans(normalize(body))
    pattern = re.compile(re.escape(normalize(trigger)), re.IGNORECASE)
    for match in pattern.finditer(text):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        if _WORD.match(before) or _WORD.match(after):
            continue                       # a word character on either side is not a tag
        return True
    return False


class DebounceStore(Protocol):
    """Keep persistence structural to avoid importing infrastructure into tag matching."""

    async def read_all(self) -> list[tuple[str, str, int]]: ...

    async def prune_before(self, *, before_ms: int) -> int: ...

    async def record_allowed(
        self, *, platform: str, conversation_id: str, at_ms: int
    ) -> None: ...


def _room(key: Hashable) -> tuple[str, str] | None:
    """Recognize production platform and conversation pairs, otherwise return None."""
    if (
        type(key) is tuple
        and len(key) == 2
        and isinstance(key[0], str)
        and isinstance(key[1], str)
    ):
        return key[0], key[1]
    return None


class Debounce:
    """Blocked tags leave the window unchanged so bursts cannot starve a room. Spawn writes because
    awaiting between admission and enqueue could reorder concurrent tags. Without a store the window
    resets on restart."""

    def __init__(
        self,
        min_interval_seconds: float,
        *,
        # Persist wall time because monotonic timestamps are meaningless across restarts.
        clock: Callable[[], float] = time.time,
        store: DebounceStore | None = None,
        spawn: Callable[[Coroutine[Any, Any, None]], Any] | None = None,
    ) -> None:
        # A store with nowhere to spawn would look configured and persist nothing.
        if store is not None and spawn is None:
            raise ValueError(
                "Debounce(store=...) needs a spawn: allow() is synchronous by "
                "design (nora.engagement.stages.admission) and cannot await the "
                "write itself"
            )
        self._interval = float(min_interval_seconds)
        self._clock = clock
        self._store = store
        self._spawn = spawn
        self._last: dict[Hashable, float] = {}

    async def hydrate(self) -> int:
        """Prune expired windows before loading because they cannot affect admission. Hydrate before
        listening because synchronous checks cannot await storage. Without a store this is a
        no-op."""
        if self._store is None:
            return 0
        now_ms = int(self._clock() * 1000)
        await self._store.prune_before(before_ms=now_ms - int(self._interval * 1000))
        rows = await self._store.read_all()
        for platform, conversation_id, at_ms in rows:
            self._last[(platform, conversation_id)] = at_ms / 1000.0
        return len(rows)

    def allow(self, key: Hashable, *, note: bool = True) -> bool:
        """Whether a tag is no repeat. `note=False` leaves it to the caller to `note` it."""
        last = self._last.get(key)
        if last is not None and (self._clock() - last) < self._interval:
            return False
        if note:
            self.note(key)
        return True

    def note(self, key: Hashable) -> None:
        """Open the window: a tag of `key` within it is a repeat."""
        now = self._clock()
        self._last[key] = now
        self._persist(key, now)

    def _persist(self, key: Hashable, now: float) -> None:
        """Persist allowed tags off-path so write failures cannot refuse admission."""
        if self._store is None or self._spawn is None:
            return
        room = _room(key)
        if room is None:
            return
        coro = self._store.record_allowed(
            platform=room[0], conversation_id=room[1], at_ms=int(now * 1000),
        )
        try:
            self._spawn(coro)
        except Exception:  # a failed mirror must never refuse a tag
            # CLOSED, not dropped: an un-awaited coroutine object emits a
            # RuntimeWarning at collection, and a warning about a write nobody
            # asked for is how a real one gets tuned out.
            coro.close()
            log.debug("debounce state not persisted for %r", room, exc_info=True)

    def sweep(self, older_than: float) -> int:
        """Remove entries older than the supplied seconds to bound growth across conversations."""
        now = self._clock()
        stale = [key for key, last in self._last.items() if now - last > older_than]
        for key in stale:
            del self._last[key]
        return len(stale)
