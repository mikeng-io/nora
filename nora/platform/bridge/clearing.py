"""What a bridge captured goes seven days after it came in, once Nora has finished with it. The rule
is here; the bridges that are not Python follow it from the same cases
(`tests/fixtures/bridge_clearing.json`)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nora.infra.sql.bridge_store import SqlBridgeStore

from .envelope import canonical_digest
from .intake import IntakeProducer
from .journal import Journal, JournalError
from .queue import StreamProducer
from .service import JournalPublisher

log = logging.getLogger("nora.platform.bridge.clearing")

DAY_SECONDS = 24 * 3600.0
KEPT_SECONDS = 7 * DAY_SECONDS
#: The hand-over after a start comes first.
FIRST_LOOK_SECONDS = 60.0
LOOK_SECONDS = 600.0
#: A hand-over that is busy this long is asked again at the next look.
PLACE_SECONDS = 300.0
#: Beside the journal. Whoever runs Nora makes it to allow the first clearing of what is there.
ALLOWED = "clearing-allowed"
#: This one it makes itself once it was allowed. A leave that somebody took back is not given again
#: at the next start, even where the bridge holds nothing.
BEGUN = "clearing-begun"

Captured = tuple[int, Mapping[str, Any]]
#: Of captured lines (place, envelope), the places of those Nora has finished with.
Finished = Callable[[Sequence[Captured]], Awaitable[Collection[int]]]


def _place(entry: str) -> tuple[int, int]:
    at, _, nth = entry.partition("-")
    return int(at), int(nth or 0)


def is_finished(entry: str | None, given: str, waiting: Collection[str]) -> bool:
    """Whether Nora has finished with a queue entry: it was given to her, and she keeps it no
    longer as waiting. One the queue does not know is not."""
    return entry is not None and _place(entry) <= _place(given) and entry not in waiting


def finished_by_queue(producer: StreamProducer) -> Finished:
    async def finished(lines: Sequence[Captured]) -> Collection[int]:
        reached = await producer.reached()
        if reached is None:
            return ()
        entries = await producer.entries_of([str(env["source_key"]) for _, env in lines])
        return {place for (place, _), entry in zip(lines, entries, strict=True)
                if is_finished(entry, *reached)}
    return finished


def finished_by_intake(publisher: JournalPublisher, store: SqlBridgeStore) -> Finished:
    """Over `intake` a line is hers once it is handed over, and finished once its record is."""
    async def finished(lines: Sequence[Captured]) -> Collection[int]:
        handed = [(place, env) for place, env in lines if place < publisher.offset]
        if not handed:
            return ()
        first = handed[0][1]
        unfinished = await store.unfinished_sources(
            platform=str(first["platform"]), account_key=str(first["account_key"]))
        return {place for place, env in handed
                if canonical_digest(str(env["source_key"])) not in unfinished}
    return finished


def files_named(envelope: Mapping[str, Any]) -> Iterable[str]:
    """The keys of the files an envelope speaks of."""
    message = envelope.get("message")
    media = message.get("media") if isinstance(message, Mapping) else None
    for one in [*(envelope.get("attachments") or ()), *(media or ())]:
        yield str(one.get("key") or one.get("platform_id") or "")


@dataclass(frozen=True)
class _Lines:
    gone: tuple[int, ...]
    ends: list[int]
    named: frozenset[str]  # the files of the lines that stay
    unfinished: int  # lines that stay only because Nora has not finished with them


class Clearing:
    """Takes out of one bridge's journal and folders what is no longer needed. Nothing waits for it,
    and whatever goes wrong in it only leaves things where they are."""

    def __init__(
        self, *, journal: Journal, journal_path: Path, publisher: JournalPublisher,
        finished: Finished, folders: Sequence[Path] = (),
        set_aside: Callable[[], Iterable[Mapping[str, Any]]] = tuple,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._journal, self._publisher = journal, publisher
        self._finished, self._folders, self._set_aside = finished, tuple(folders), set_aside
        self._now, self._sleep = now, sleep
        self._allowed = journal_path.with_name(ALLOWED)
        self._begun = journal_path.with_name(BEGUN)
        journal.drop_leftover()
        # Asked before anything is captured: a new installation holds nothing anybody could miss.
        self._new = not self._allowed.exists() and not self._begun.exists() and (
            self._holds_nothing())
        self._told_waiting = self._told_fault = False
        self._told_unfinished = 0

    def _holds_nothing(self) -> bool:
        try:
            return not any("envelope" in record for record in self._journal.recover()) and not any(
                any(folder.iterdir()) for folder in self._folders if folder.is_dir())
        except (OSError, JournalError):
            return False

    async def run(self) -> None:
        """Look for as long as the bridge runs, and clear once a day."""
        cleared_at: float | None = None
        await self._sleep(FIRST_LOOK_SECONDS)
        while True:
            due = cleared_at is None or self._now() - cleared_at >= DAY_SECONDS
            if due and (not self._told_waiting or self._allowed.exists()):
                try:
                    if await self.once():
                        cleared_at = self._now()
                    self._told_fault = False
                except Exception as exc:  # noqa: BLE001 — a fault here stops nothing of the bridge
                    if not self._told_fault:
                        log.warning("nothing is cleared for now (%s); it is tried again",
                                    type(exc).__name__)
                    self._told_fault = True
            await self._sleep(LOOK_SECONDS)

    async def once(self) -> bool:
        """Clear, or say what a first clearing would take; False when it is still to be done."""
        if self._new:
            self._allowed.touch()
            self._new = False
        upto = self._journal.settled()
        if upto is None:
            return False
        limit = self._now() - KEPT_SECONDS
        lines = await self._lines(upto, limit)
        self._tell_unfinished(lines.unfinished)
        spare = await asyncio.to_thread(self._spare, lines.named, limit)
        size = sum(size for _, size in spare)
        if not self._allowed.exists():
            if not self._told_waiting:
                log.warning(
                    "the first clearing waits to be allowed: it would take %d journal lines and %d "
                    "files (%d bytes) older than seven days", len(lines.gone), len(spare), size)
            self._told_waiting = True
            return False
        # The files first: on a full disk they make the room that a copy of the journal needs.
        for nth, (path, _) in enumerate(spare):
            if path.stat().st_mtime < limit:  # looked at again: the same file may have come anew
                path.unlink()
            if nth % 20 == 19:
                await asyncio.sleep(0)
        self._begun.touch()
        if lines.gone:
            shorter = await asyncio.to_thread(self._journal.without, lines.gone, lines.ends)
            try:
                await asyncio.wait_for(self._publisher.shorten(shorter), PLACE_SECONDS)
            finally:
                shorter.drop()
        if lines.gone or spare:
            log.info("cleared %d journal lines and %d files (%d bytes) older than seven days",
                     len(lines.gone), len(spare), size)
        return True

    async def _lines(self, upto: int, limit: float) -> _Lines:
        records, ends = await asyncio.to_thread(self._journal.lines, upto)
        old: list[Captured] = []
        others: list[int] = []
        at_ms = 0
        for place, record in enumerate(records):
            envelope = record.get("envelope")
            told = envelope or record.get("ambiguous") or {}
            # A line without a time of its own is as old as the one before it.
            at_ms = int(told.get("received_ms") or at_ms)
            if at_ms >= limit * 1000:
                continue
            if envelope is None:
                others.append(place)
            else:
                old.append((place, envelope))
        finished = frozenset(await self._finished(old)) if old else frozenset()
        gone = sorted([*others, *finished])
        out = set(gone)
        kept = [record["envelope"] for place, record in enumerate(records)
                if place not in out and "envelope" in record]
        return _Lines(tuple(gone), ends, frozenset(
            name for envelope in [*kept, *self._set_aside()] for name in files_named(envelope)),
            len(old) - len(finished))

    def _spare(self, named: Collection[str], limit: float) -> list[tuple[Path, int]]:
        """The files older than the limit that no line which stays speaks of, with their size."""
        found = []
        for folder in self._folders:
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                stat = path.lstat()
                if path.is_file() and stat.st_mtime < limit and path.name not in named:
                    found.append((path, stat.st_size))
        return found

    def _tell_unfinished(self, count: int) -> None:
        if count and not self._told_unfinished:
            log.warning("%d arrivals older than seven days stay, with their files: Nora is not "
                        "known to have finished with them", count)
        self._told_unfinished = count


def clearing_of(
    *, journal: Journal, journal_path: Path, publisher: JournalPublisher,
    producer: StreamProducer | IntakeProducer, store: SqlBridgeStore,
    folders: Sequence[Path] = (),
) -> Clearing:
    """The clearing of a Python bridge. Make it before the bridge captures anything."""
    if not isinstance(producer, IntakeProducer):
        return Clearing(journal=journal, journal_path=journal_path, publisher=publisher,
                        finished=finished_by_queue(producer), folders=folders)
    spool = producer.spool
    return Clearing(
        journal=journal, journal_path=journal_path, publisher=publisher,
        finished=finished_by_intake(publisher, store), folders=folders,
        set_aside=lambda: [entry["envelope"] for entry in spool.set_aside_entries()
                           if isinstance(entry.get("envelope"), dict)])
