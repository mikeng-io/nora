"""Fsync accepted transitions before enqueue so a restart replays the journal tail. Length framing
permits recovery from a torn last record. Require a successful append and fsync probe before
receiving on every restart."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import zlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("nora.platform.bridge.journal")

#: How often a journal that cannot be written or read is tried again.
JOURNAL_RETRY_SECONDS = 10.0
#: How many records wait in memory at most; beyond that one is refused as before.
MOST_HELD = 10_000


class JournalError(RuntimeError):
    """Capture is durably broken — the supervising bridge must stop upstream."""


def _transition_of(
    record: dict[str, Any],
) -> tuple[str, str, int, str | None] | None:
    """Read transition metadata committed with its event so crashes cannot advance it alone."""
    t = record.get("transition")
    if not isinstance(t, dict):
        return None
    key, state, seq = t.get("key"), t.get("state"), t.get("seq")
    if not isinstance(key, str) or not isinstance(state, str) or seq is None:
        return None
    upstream = t.get("upstream")
    try:
        return key, state, int(seq), upstream if isinstance(upstream, str) else None
    except (TypeError, ValueError):
        return None


def _line(record: dict[str, Any]) -> bytes:
    payload = json.dumps(record, separators=(",", ":")).encode()
    return b"%d %d %b\n" % (len(payload), zlib.crc32(payload), payload)


class Journal:
    """The one owner of its file: it alone knows where the next line goes, and brings the end in
    order before it writes one. What it is asked to hold and cannot write waits in memory, belongs
    to `recover` like the rest, and is written first."""

    def __init__(self, path: Path, *, max_bytes: int = 512 * 1024 * 1024) -> None:
        self._path = path
        self._max = max_bytes
        # Where the last whole line ends, None until the file has been looked at.
        self._end: int | None = None
        self._held: list[dict[str, Any]] = []
        # None until the first read rebuilds transition identities from durable records. Each
        # append keeps them current.
        self._transitions: dict[str, tuple[str, int, str | None]] | None = None
        #: The last write failed; until one succeeds nothing more reaches the disk.
        self.unwritable = False
        self._unreadable = False

    @property
    def broken(self) -> bool:
        """The last write to it, or the last reading of it, failed. It stays so until one succeeds,
        and it does not mend by the platform coming back: health says it at any time."""
        return self.unwritable or self._unreadable

    @property
    def holding(self) -> bool:
        return bool(self._held)

    def probe(self) -> None:
        """Prove append+fsync works, before upstream starts and to see whether it is mended. What
        was held is on disk after it."""
        self._write([{"probe": True}])

    def append(self, record: dict[str, Any], *, hold: bool = False) -> None:
        """Write one record durably, or raise and leave nothing of it. With `hold` one that cannot
        be written waits in memory instead."""
        try:
            self._write([record])
        except JournalError as exc:
            if not hold or len(self._held) >= MOST_HELD:
                raise
            if not self._held:
                log.error("journal cannot be written; what arrives waits in memory: %s", exc)
            self._held.append(record)
        t = _transition_of(record)
        if t is not None and self._transitions is not None:
            # A record that was refused must not advance the sequence of the next one.
            self._transitions[t[0]] = (t[1], t[2], t[3])

    def _write(self, records: list[dict[str, Any]]) -> None:
        """All that is held and then `records`, at the end of the last whole line."""
        lines = b"".join(map(_line, [*self._held, *records]))
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            end = self._settled_end()
            if end > self._max:
                raise JournalError(f"journal {self._path} over capacity {self._max}")
            with self._path.open("ab") as fh:
                fh.write(lines)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            self.unwritable = True
            raise JournalError(f"journal append failed: {type(exc).__name__}") from exc
        except JournalError:
            self.unwritable = True
            raise
        self._end = end + len(lines)
        self.unwritable = False
        self._held.clear()

    def _settled_end(self) -> int:
        """Cut what a crash or a failed write left: a line behind it would make it damage."""
        size = self._path.stat().st_size if self._path.exists() else 0
        end = self._end
        if end is None or size < end or (size > end and not self.unwritable):
            _records, end, _damage = _whole_lines(self._path.read_bytes() if size else b"")
        if size > end:
            log.warning("journal %s: truncating torn tail of %d bytes", self._path, size - end)
            os.truncate(self._path, end)
        self._end = end
        return end

    def transition_ledger(self) -> dict[str, tuple[str, int, str | None]]:
        """Rebuild clockless state and identity from the same journal bytes used for replay so
        restarts agree with live capture. Reject interior corruption because the ledger cannot be
        verified."""
        if self._transitions is None:
            states: dict[str, tuple[str, int, str | None]] = {}
            for record in self.recover():
                t = _transition_of(record)
                if t is not None:
                    states[t[0]] = (t[1], t[2], t[3])
            self._transitions = states
        return self._transitions

    def recover(self) -> list[dict[str, Any]]:
        """Every record in order, those held in memory last. Changes nothing: a torn last line is
        left out here and taken away by the next write. Raises on interior corruption, which would
        silently lose or reorder later events."""
        try:
            data = self._path.read_bytes() if self._path.exists() else b""
        except OSError as exc:
            self._unreadable = True
            raise JournalError(f"journal cannot be read: {type(exc).__name__}") from exc
        if self.unwritable and self._end is not None:
            data = data[:self._end]  # a write that failed is no record, however whole it looks
        records, _end, damage = _whole_lines(data)
        self._unreadable = damage is not None
        if damage is not None:
            raise JournalError(
                f"journal {self._path}: interior corruption at byte {damage}; "
                "refusing to replay past it")
        return [*records, *self._held]


def _whole_lines(data: bytes) -> tuple[list[dict[str, Any]], int, int | None]:
    """The records, where the last whole line ends, and where damage begins before another line."""
    records: list[dict[str, Any]] = []
    pos, end, damage = 0, 0, None
    while (nl := data.find(b"\n", pos)) >= 0:
        try:
            size, crc, payload = data[pos:nl].split(b" ", 2)
            if (int(size), int(crc)) != (len(payload), zlib.crc32(payload)):
                raise ValueError("not what was written")
            records.append(json.loads(payload))
        except ValueError:
            if nl + 1 >= len(data):
                break
            damage = pos if damage is None else damage
        pos = end = nl + 1
    return records, end, damage


async def until_writable(
    journal: Journal, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Try a journal that cannot be written until it can, and all that was held is on disk."""
    while journal.unwritable:
        await sleep(JOURNAL_RETRY_SECONDS)
        with contextlib.suppress(JournalError):
            journal.probe()
