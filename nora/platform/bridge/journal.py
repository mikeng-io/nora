"""Fsync accepted transitions before enqueue so a restart replays the journal tail. Length framing
permits recovery from a torn last record. Require a successful append and fsync probe before
launching signal-cli on every restart."""

from __future__ import annotations

import json
import logging
import os
import zlib
from pathlib import Path
from typing import Any

log = logging.getLogger("nora.platform.bridge.journal")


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


class Journal:
    def __init__(self, path: Path, *, max_bytes: int = 512 * 1024 * 1024) -> None:
        self._path = path
        self._max = max_bytes
        # None until the first read rebuilds transition identities from durable records. Each
        # successful append keeps them current.
        self._transitions: dict[str, tuple[str, int, str | None]] | None = None
        self._unwritable = self._unreadable = False

    @property
    def broken(self) -> bool:
        """The last write to it, or the last reading of it, failed. It stays so until one succeeds,
        and it does not mend by the platform coming back: health says it at any time."""
        return self._unwritable or self._unreadable

    def probe(self) -> None:
        """Preflight: prove append+fsync works. Called before upstream starts."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._unwritable = True
            raise JournalError(
                f"journal dir cannot be created: {type(exc).__name__}") from exc
        self.append({"probe": True})

    def append(self, record: dict[str, Any]) -> None:
        payload = json.dumps(record, separators=(",", ":")).encode()
        line = (str(len(payload)).encode() + b" "
                + str(zlib.crc32(payload)).encode() + b" " + payload + b"\n")
        if self._unwritable:
            self.recover()  # half a line of the write that failed would ruin the next one
        try:
            if self._path.exists() and self._path.stat().st_size > self._max:
                raise JournalError(f"journal {self._path} over capacity {self._max}")
            with self._path.open("ab") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            self._unwritable = False
            t = _transition_of(record)
            if t is not None and self._transitions is not None:
                # Cache coherence: the durable step counts only AFTER fsync —
                # a failed append must not advance the sequence a later
                # resolve would hand to a different event.
                self._transitions[t[0]] = (t[1], t[2], t[3])
        except JournalError:
            self._unwritable = True
            raise
        except OSError as exc:
            self._unwritable = True
            raise JournalError(
                f"journal append failed: {type(exc).__name__}") from exc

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
        """Truncate only a torn final record because crashes can interrupt the last append. Raise on
        interior corruption to prevent silent loss or reordering of later events."""
        try:
            records = self._intact()
        except JournalError:
            self._unreadable = True
            raise
        except OSError as exc:
            self._unreadable = True
            raise JournalError(f"journal cannot be read: {type(exc).__name__}") from exc
        self._unreadable = False
        return records

    def _intact(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self._path.open("rb") as fh:
            data = fh.read()
        pos = intact_end = 0
        while pos < len(data):
            nl = data.find(b"\n", pos)
            if nl < 0:
                break  # torn tail — unterminated last line
            line = data[pos:nl]
            parts = line.split(b" ", 2)
            try:
                ok = len(parts) == 3 and int(parts[0]) == len(parts[2]) and (
                    int(parts[1]) == zlib.crc32(parts[2]))
            except (ValueError, json.JSONDecodeError):
                ok = False
            if not ok:
                if nl + 1 >= len(data):
                    break  # malformed LAST line — torn tail
                raise JournalError(
                    f"journal {self._path}: interior corruption at byte {pos}; "
                    "refusing to replay past it")
            records.append(json.loads(parts[2]))
            pos = nl + 1
            intact_end = pos
        if intact_end < len(data):
            log.warning("journal %s: truncating torn tail of %d bytes",
                        self._path, len(data) - intact_end)
            with self._path.open("r+b") as fh:
                fh.truncate(intact_end)
        return records
