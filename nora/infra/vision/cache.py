"""Back the in-memory description LRU with durable storage because recurring attachments should
not incur another model call after a restart. A hit in another room still needed that room to
hold the same bytes, so a shared hit leaks nothing about where else the image appeared.
"""

from __future__ import annotations

from collections import OrderedDict

from nora.domain.media import MediaBlob
from nora.domain.ports import MediaDescriptionStore


class VisionCache:
    """sha256 → raw MiMo description, bounded to `maxsize` most-recent entries,
    read-through to `store` when memory misses."""

    def __init__(
        self, *, maxsize: int = 256, store: MediaDescriptionStore | None = None,
    ) -> None:
        self._maxsize = max(1, maxsize)
        self._data: OrderedDict[str, str] = OrderedDict()
        self._store = store

    def get(self, key: str) -> str | None:
        """The stored description for `key`, or None. A hit is promoted to
        most-recently-used so the bound evicts genuinely cold entries."""
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key: str, value: str) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    async def aget(self, key: str) -> str | None:
        """Warm memory from durable hits so frequent repeats stay cheap and restarts preserve
        prior readings.
        """
        hit = self.get(key)
        if hit is not None or self._store is None:
            return hit
        durable = await self._store.describe(sha256=key)
        if durable is not None:
            self.put(key, durable)
        return durable

    async def aput(self, key: str, value: str, *, model: str) -> None:
        """Cache raw descriptions at both levels and screen on every serve so cache hits cannot
        bypass disclosure. Empty platform and token skip sticker lookup.
        """
        self.put(key, value)
        if self._store is not None:
            await self._store.remember(
                platform="", token="",
                blob=MediaBlob(sha256=key, media_type="", size=0),
                description=value, model=model,
            )

    def __len__(self) -> int:
        return len(self._data)
