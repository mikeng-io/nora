"""State behind the social write bridge: account halts, spent nonces and call spacing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from nora.domain.social_actions import HALT_CODES, RateLimit, closed_code

log = logging.getLogger("nora.social.write_bridge")

UNREADABLE = "halt_store_unreadable"


@dataclass(frozen=True, slots=True)
class HaltRecord:
    """Persisted account-wide halt written when the platform pushes back."""

    account: str
    reason: str
    halted_at: str


def _records(raw: object) -> dict[str, HaltRecord]:
    """Parse the whole file or raise: a skipped entry would be a forgotten halt."""
    if not isinstance(raw, dict):
        raise ValueError("halt state is not an object")
    records: dict[str, HaltRecord] = {}
    for account, entry in raw.items():
        if not isinstance(entry, dict) or not account:
            raise ValueError("halt entry is malformed")
        reason, halted_at = entry.get("reason"), entry.get("halted_at")
        if not isinstance(reason, str) or reason not in HALT_CODES \
                or not isinstance(halted_at, str):
            raise ValueError("halt entry is malformed")
        datetime.fromisoformat(halted_at)
        records[account] = HaltRecord(account, reason, halted_at)
    return records


class DurableHaltStore:
    """Account-wide halts in one atomic JSON file. A file that cannot be read or understood
    halts every account until an operator recovers one."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._halted: dict[str, HaltRecord] = {}
        self._unreadable_since: str | None = None
        try:
            self._halted = _records(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("halt state is unreadable; every account is halted until recovery")
            self._unreadable_since = datetime.now(UTC).isoformat()

    def _persist(self, halted: Mapping[str, HaltRecord]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            account: {"reason": record.reason, "halted_at": record.halted_at}
            for account, record in sorted(halted.items())
        }
        tmp = self._path.with_name(f".{self._path.name}.{secrets.token_hex(6)}.tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self._path)
        directory = os.open(self._path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def get(self, account: str) -> HaltRecord | None:
        if self._unreadable_since is not None:
            return HaltRecord(account, UNREADABLE, self._unreadable_since)
        return self._halted.get(account)

    def is_halted(self, account: str) -> bool:
        return self.get(account) is not None

    def halt(self, account: str, *, reason: str, at: datetime) -> None:
        """Halt in memory first, so a failed write still stops this process."""
        self._halted[account] = HaltRecord(
            account, closed_code(reason, "checkpoint"), at.astimezone(UTC).isoformat())
        if self._unreadable_since is not None:
            return
        try:
            self._persist(self._halted)
        except OSError:
            log.exception("halt state could not be written; the halt holds until a restart")

    def recover(self, account: str) -> bool:
        """Operator recovery. Raises OSError, and stays halted, when it cannot be written."""
        if not self.is_halted(account):
            return False
        kept = {name: record for name, record in self._halted.items() if name != account}
        if self._unreadable_since is not None:
            # ponytail: one session per bridge, so recovering it retires the whole bad file.
            # The file is kept beside the new one for the operator to read.
            stamp = f"{int(time.time())}-{secrets.token_hex(3)}"
            os.link(self._path, self._path.with_name(f"{self._path.name}.unreadable-{stamp}"))
        self._persist(kept)
        self._halted, self._unreadable_since = kept, None
        return True


NonceClaim = Literal["claimed", "replayed", "unavailable"]


class NonceLedger:
    """Spent token nonces in SQLite, so a restart cannot make a token usable again."""

    #: Kept past expiry, so a clock set back an hour still refuses a spent token.
    _GRACE_SECONDS = 3600

    def __init__(self, path: Path, *, max_entries: int = 10_000) -> None:
        self._path = path
        self._max_entries = max_entries

    def claim(self, nonce: str, *, expires_at: int, now_s: int) -> NonceClaim:
        """Spend the nonce durably. Anything but `claimed` refuses the act: a full or
        unwritable ledger cannot show that the token is new."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=5, isolation_level=None)) as db:
                db.execute("PRAGMA synchronous = FULL")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS spent_nonce"
                    " (nonce TEXT PRIMARY KEY, expires_at INTEGER NOT NULL)"
                )
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "DELETE FROM spent_nonce WHERE expires_at <= ?",
                    (now_s - self._GRACE_SECONDS,),
                )
                (held,) = db.execute("SELECT count(*) FROM spent_nonce").fetchone()
                claimed = held < self._max_entries and db.execute(
                    "INSERT INTO spent_nonce VALUES (?, ?) ON CONFLICT DO NOTHING",
                    (nonce, expires_at),
                ).rowcount == 1
                db.execute("COMMIT")
        except (OSError, sqlite3.Error):
            log.exception("spent nonces could not be recorded; refusing the act")
            return "unavailable"
        if claimed:
            return "claimed"
        return "unavailable" if held >= self._max_entries else "replayed"


def _random_jitter(bound: float) -> float:
    return secrets.SystemRandom().uniform(0.0, bound)


class ActionRateLimiter:
    """Hard sliding-window ceiling with spacing and jitter for each account and verb."""

    # ponytail: the window is process memory, so a bridge restart opens a fresh hour. Keep it
    # in the nonce ledger if the bridge ever restarts often enough to matter.
    def __init__(
        self,
        limits: Mapping[str, RateLimit],
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter_fn: Callable[[float], float] = _random_jitter,
    ) -> None:
        self._limits = dict(limits)
        self._clock = clock
        self._sleep = sleep
        self._jitter_fn = jitter_fn
        self._history: defaultdict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._locks: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)

    async def acquire(self, account: str, verb: str) -> bool:
        """Wait for this verb's turn and reserve one slot; False when the window is full.
        The lock covers the wait, so a burst cannot check the same free slot twice."""
        limit = self._limits.get(verb)
        if limit is None:
            return False
        key = (account, verb)
        async with self._locks[key]:
            bucket, now = self._history[key], self._clock()
            while bucket and bucket[0] <= now - limit.window_seconds:
                bucket.popleft()
            if len(bucket) >= limit.max_calls:
                return False
            wait = max(0.0, bucket[-1] + limit.min_spacing_seconds - now) if bucket else 0.0
            if limit.jitter_seconds > 0:
                wait += self._jitter_fn(limit.jitter_seconds)
            if wait > 0:
                await self._sleep(wait)
            bucket.append(self._clock())
            return True


__all__ = ["UNREADABLE", "ActionRateLimiter", "DurableHaltStore", "HaltRecord", "NonceLedger"]
