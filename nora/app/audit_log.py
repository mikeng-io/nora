"""Keep what this process says happened: an entry is noted at once and written beside the work, in
order and by one writer, so a database that is slow or away costs the entry and never the work."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import replace
from itertools import islice
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.revisions import read_manifest
from nora.domain.audit_log import Ending, Entry, keep_audit_log
from nora.infra.sql.audit_log import Lost, SqlAuditLog, Written
from nora.infra.version import DEFAULT_MANIFEST_PATH
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate, attached, current_span_ids

log = logging.getLogger("nora.app.audit_log")

#: How a lost entry is counted, and one that lost what it was part of.
_STAGE, _WHOLE_STAGE = "audit_log", "audit_log_whole"
_WAITING, _AT_ONCE = 5000, 200
_WRITE_SECONDS = 15.0
_SIGN_SECONDS = 60.0


class _Store(Protocol):
    async def write(self, rows: Sequence[Written]) -> Lost: ...

    async def sign(self) -> None: ...

    async def end_run(self) -> None: ...

    async def close_left(self) -> int: ...

    async def forget_old(self) -> int: ...


class AuditLogRecord:
    """The one writer of a process. `add` and `end` never raise and never wait."""

    def __init__(
        self, store: _Store, metrics: Metrics, *,
        spawn: Callable[[Coroutine[Any, Any, None]], object],
    ) -> None:
        self._store, self._metrics, self._spawn = store, metrics, spawn
        self._waiting: dict[UUID, Written] = {}
        self._writing = self._stopping = False
        self._one_at_a_time = asyncio.Lock()

    def stopping(self) -> None:
        """This process is about to stop: what is broken off from now on is left to a restart."""
        self._stopping = True

    def add(self, entry: Entry) -> None:
        if not entry.place.private and entry.trace_id is None:
            trace_id, span_id = current_span_ids()
            if trace_id and span_id:
                entry = replace(entry, trace_id=trace_id, span_id=span_id)
        if entry.pass_id is not None:  # its span; a tool's may be the same one
            annotate(**{"nora.audit_log.entry": str(entry.id)})
        self._note(Written(entry, ending=self._told(entry.ending)))

    def end(self, entry: Entry, ending: Ending) -> None:
        waiting = self._waiting.get(entry.id)
        if waiting is not None:
            waiting.ending = self._told(ending)
        else:
            self._note(Written(entry, new=False, ending=self._told(ending)))

    def _told(self, ending: Ending | None) -> Ending | None:
        if self._stopping and ending is not None and ending.reason == "stopped":
            return replace(ending, reason="restart")
        return ending

    def _note(self, row: Written) -> None:
        try:
            if len(self._waiting) >= _WAITING:
                self._lose(1)
                return
            self._waiting[row.entry.id] = row
            if not self._writing:
                writing = self._write()
                try:
                    self._spawn(writing)
                except BaseException:
                    writing.close()
                    raise
                self._writing = True
        except Exception as exc:  # noqa: BLE001 — nothing is lost for its entry
            log.error("an entry was not written: %s", type(exc).__name__)
            self._lose(len(self._waiting))
            self._waiting.clear()

    def _lose(self, entries: int) -> None:
        self._metrics.inc("nora_errors_total", entries, stage=_STAGE)

    async def _write(self) -> None:
        taken: list[Written] = []
        try:
            # Not part of the trace whose entry happened to be noted first.
            with attached(None):
                async with self._one_at_a_time:
                    while self._waiting:
                        taken = list(islice(self._waiting.values(), _AT_ONCE))
                        for row in taken:
                            del self._waiting[row.entry.id]
                        try:
                            async with asyncio.timeout(_WRITE_SECONDS):
                                lost = await self._store.write(taken)
                            taken = []
                            if lost.entries:
                                self._lose(lost.entries)
                            if lost.wholes:
                                self._metrics.inc(
                                    "nora_errors_total", lost.wholes, stage=_WHOLE_STAGE)
                        except Exception as exc:  # noqa: BLE001 — its text may quote a row
                            log.error("entries were not written: %s", type(exc).__name__)
                            self._lose(len(taken))
                            taken = []
        finally:
            self._writing = False
            if taken:  # stopped in the middle of it
                self._lose(len(taken))

    async def prune_all(self) -> int:
        """Close what runs that are gone left open, and delete what is older than it is kept. It
        signs first, so that no other process takes this one for gone."""
        await self._store.sign()
        await self._store.close_left()
        return await self._store.forget_old()

    async def give_signs(self) -> None:
        """Say once a minute that this process goes on, and close what one that is gone left."""
        while True:
            try:
                await self._store.sign()
                await self._store.close_left()
            except Exception as exc:  # noqa: BLE001 — the next minute tries again
                log.error("no sign was given: %s", type(exc).__name__)
                self._metrics.inc("nora_errors_total", stage="audit_log_sign")
            await asyncio.sleep(_SIGN_SECONDS)

    async def close(self) -> None:
        """Write what still waits, once nothing is left that could still end, and say that this
        process stopped. All of it has the time of one write: what closes after it needs the rest
        of the time a stop is given."""
        try:
            async with asyncio.timeout(_WRITE_SECONDS):
                await self._write()
                await self._store.end_run()
        except Exception as exc:  # noqa: BLE001 — a later process closes what this one left
            log.error("the end of this process was not written: %s", type(exc).__name__)
            self._lose(len(self._waiting))
            self._waiting.clear()


def start_audit_log(
    engine: AsyncEngine, metrics: Metrics, spawn: Callable[[Coroutine[Any, Any, None]], object],
    *, service: str = "nora",
) -> AuditLogRecord:
    """Keep every entry that this process makes from now on, and give back the record."""
    version = read_manifest(DEFAULT_MANIFEST_PATH)["version"] or "unknown"
    record = AuditLogRecord(SqlAuditLog(engine, service, version), metrics, spawn=spawn)
    keep_audit_log(record)
    return record
