"""The record of operations of a process that has no database of its own, such as the social writer
(docs/design/api/conventions.md «Operations»): a file that holds an identity before its effect
begins, so a restart neither forgets it nor does it again."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    operation_digest,
)
from nora.domain.operation_records import Effect

T = TypeVar("T")
log = logging.getLogger("nora.infra.operation_records")

_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_NO_PAYLOAD = (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
_TABLE = (
    "CREATE TABLE IF NOT EXISTS operation (actor TEXT NOT NULL, id TEXT NOT NULL,"
    " kind TEXT NOT NULL, subject TEXT, digest TEXT NOT NULL, recorded_at REAL NOT NULL,"
    " outcome TEXT, reason TEXT, said TEXT, PRIMARY KEY (actor, id))")


class FileOperationRecords:
    """`OperationRecords` in SQLite: one contract's operations in one file that one process writes.
    `keep` is how long one could still be sent: an older identity is forgotten, and would be new."""

    def __init__(
        self, path: Path, *, source: str, keep: timedelta,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._path, self._source, self._keep, self._clock = path, source, keep, clock
        # One thread of its own, so a slow disk takes nobody else's and writes keep their order.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="operation-records")
        self._in_flight: dict[tuple[str, str], object] = {}

    async def submit(self, request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        """Run `effect` once for this identity, or answer as its record stands. An effect whose end
        is not known, because it raised or could not be written down, is `uncertain`."""
        body = request.payload
        key, mine = (json.dumps(request.caller.actor), str(body.id)), object()
        first = self._in_flight.setdefault(key, mine) is mine
        try:
            # What was sent, never a default: a later release may add one, and the same bytes are
            # then still the same operation.
            digest = operation_digest(body.model_dump(mode="json", exclude_unset=True))
            subject = getattr(body, "subject", None)
            try:
                held = await self._write(
                    lambda db: self._begin(db, key, body.kind, subject, digest))
            except (OSError, sqlite3.Error) as exc:
                log.error("operation not begun, its record is away: %s", type(exc).__name__)
                return self._answer(OperationOutcome.UNAVAILABLE, None)
            if held["digest"] != digest:
                return self._answer(OperationOutcome.REJECTED, {
                    "id": key[1], "kind": body.kind, "subject": subject, "outcome": "rejected",
                    "reason": "operation_conflict", "recorded_at": held["recorded_at"]})
            if not held["new"]:
                return self._standing(held, in_flight=not first)
            try:
                ended = await effect(request)
                await self._write(lambda db: db.execute(
                    "UPDATE operation SET outcome = ?, reason = ?, said = ?"
                    " WHERE actor = ? AND id = ?",
                    (ended.outcome.value, ended.reason, json.dumps(dict(ended.said)), *key)))
            except Exception as exc:  # noqa: BLE001 — it may have happened: never a failure
                log.error("operation begun without an end: %s", type(exc).__name__)
                return self._answer(OperationOutcome.UNCERTAIN, None)
            return self._standing({**held, "outcome": ended.outcome.value, "reason": ended.reason,
                                   "said": json.dumps(dict(ended.said))}, in_flight=False)
        finally:
            if self._in_flight.get(key) is mine:
                del self._in_flight[key]

    async def get(self, request: ReadRequest) -> Read[Any]:
        """The record of an identity, for the actor it was recorded for; raises when unreadable."""
        key = (json.dumps(request.caller.actor), str(request.item_id))
        in_flight = key in self._in_flight
        held = await self._write(lambda db: self._held(db, key))
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if held is None else ReadOutcome.OK,
            payload=None if held is None else self._record(held, in_flight=in_flight),
            observed_at=self._clock(), source=self._source, scope=_SCOPE)

    async def _write(self, work: Callable[[sqlite3.Connection], T]) -> T:
        """One transaction, on the disk before it returns."""
        def _run() -> T:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA synchronous = EXTRA")  # FULL may undo one on a power cut
                db.execute(_TABLE)
                return work(db)
        return await asyncio.get_running_loop().run_in_executor(self._thread, _run)

    def _begin(
        self, db: sqlite3.Connection, key: tuple[str, str], kind: str, subject: str | None,
        digest: str,
    ) -> dict[str, Any]:
        """Take the identity, or find it taken; `new` says which."""
        now = self._clock()
        db.execute("DELETE FROM operation WHERE recorded_at < ?",
                   ((now - self._keep).timestamp(),))
        new = db.execute(
            "INSERT INTO operation (actor, id, kind, subject, digest, recorded_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (*key, kind, subject, digest, now.timestamp())).rowcount == 1
        held = self._held(db, key)
        if held is None:
            raise sqlite3.DatabaseError("the identity was not kept")
        return {**held, "new": new}

    @staticmethod
    def _held(db: sqlite3.Connection, key: tuple[str, str]) -> dict[str, Any] | None:
        row = db.execute("SELECT * FROM operation WHERE actor = ? AND id = ?", key).fetchone()
        return None if row is None else {
            **dict(row), "recorded_at": datetime.fromtimestamp(row["recorded_at"], UTC)}

    @staticmethod
    def _record(held: Mapping[str, Any], *, in_flight: bool) -> dict[str, Any]:
        """What is read back. One without an end is under way here, or was when a process ended."""
        unended = OperationOutcome.PENDING if in_flight else OperationOutcome.UNCERTAIN
        return {**json.loads(held["said"] or "{}"), "id": held["id"], "kind": held["kind"],
                "subject": held["subject"], "outcome": held["outcome"] or unended.value,
                "reason": held["reason"], "recorded_at": held["recorded_at"]}

    def _standing(self, held: Mapping[str, Any], *, in_flight: bool) -> OperationAnswer[Any]:
        record = self._record(held, in_flight=in_flight)
        return self._answer(OperationOutcome(record["outcome"]), record)

    def _answer(
        self, outcome: OperationOutcome, payload: dict[str, Any] | None,
    ) -> OperationAnswer[Any]:
        away = outcome in _NO_PAYLOAD
        return OperationAnswer(
            outcome=outcome, payload=None if away else payload, observed_at=self._clock(),
            source=self._source, scope=_SCOPE, failed_sources=(self._source,) if away else (),
            complete=not away)
