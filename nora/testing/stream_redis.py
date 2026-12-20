"""In-memory Redis Streams double preserving consumer-group pending semantics."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FakeStreamRedis:
    """Track pending entries per consumer group until acknowledgement to preserve at-least-once
    semantics. Reads return immediately."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.groups: dict[str, set[str]] = {}
        self.pending: dict[tuple[str, str], list[str]] = {}
        self._counter = 0
        self._delivered: set[tuple[str, str]] = set()

    async def xadd(self, stream: str, fields: Mapping[str, Any]) -> str:
        self._counter += 1
        mid = f"{self._counter}-0"
        self.streams.setdefault(stream, []).append(
            (mid, {str(k): str(v) for k, v in fields.items()}))
        return mid

    async def xgroup_create(self, stream: str, group: str, id: str = "0",
                            mkstream: bool = False) -> None:
        if group in self.groups.get(stream, set()):
            raise RuntimeError(f"BUSYGROUP Consumer Group name already exists: {group}")
        self.groups.setdefault(stream, set()).add(group)
        self.streams.setdefault(stream, [])

    async def xreadgroup(self, group: str, consumer: str,
                       streams: Mapping[str, str], count: int = 1,
                       block: int | None = None) -> list:
        out = []
        for stream, after in streams.items():
            if group not in self.groups.get(stream, set()):
                raise RuntimeError(
                    f"NOGROUP No such key '{stream}' or consumer group "
                    f"'{group}' in XREADGROUP with GROUP option")
            if after == "0":
                # Pending entries already delivered to this group, unacked —
                # real XREADGROUP "0" answers these without re-delivering.
                fields = dict(self.streams.get(stream, []))
                ids = [m for m in self.pending.get((stream, group), [])
                       if m in fields]
                if ids:
                    out.append((stream, [(m, fields[m]) for m in ids[:count]]))
                continue
            entries = [(mid, f) for mid, f in self.streams.get(stream, [])
                       if (stream, mid) not in self._delivered]
            for mid, _fields in entries[:count]:
                self._delivered.add((stream, mid))
                self.pending.setdefault((stream, group), []).append(mid)
            if entries:
                out.append((stream, [(mid, f) for mid, f in entries[:count]]))
        return out

    async def xautoclaim(self, stream: str, group: str, consumer: str,
                         min_idle_time: int, start_id: str,
                         count: int = 1) -> tuple:
        ids = self.pending.get((stream, group), [])
        fields = dict(self.streams.get(stream, []))
        claimed = [(mid, fields[mid]) for mid in ids if mid in fields][:count]
        return ("0-0", claimed, [])

    async def xack(self, stream: str, group: str, mid: str) -> int:
        ids = self.pending.get((stream, group), [])
        if mid in ids:
            ids.remove(mid)
            return 1
        return 0

    async def xtrim(self, stream: str, maxlen: int,
                    approximate: bool = True) -> int:
        """Keep at most the newest `maxlen` entries — the real `XTRIM
        MAXLEN ~` the runner calls after acking, bounding a pointer that
        the `computer_tasks` row is always the authority over."""
        entries = self.streams.get(stream, [])
        drop = max(0, len(entries) - maxlen)
        if drop:
            del entries[:drop]
        return drop

    async def scan_iter(self, match: str = "*", count: int = 100):
        import fnmatch as _fn
        for key in list(self.streams):
            if _fn.fnmatch(key, match):
                yield key
