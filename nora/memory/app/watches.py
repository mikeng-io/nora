"""Poll live watches, each kind at its own cadence, and record what changed since the last read."""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Protocol

from nora.memory.domain.admission_proposals import SourceReference

WatchKey = tuple[str, str]
Scalar = str | int | float | bool | None
_SCALARS = (str, int, float, bool, type(None))
#: The record key of a source with no records: its whole content.
WHOLE = ""


@dataclass(frozen=True, slots=True)
class WatchRecord:
    """One thing a source lists, such as a post: a stable key and flat fields naming its kind."""

    key: str
    fields: Mapping[str, Scalar]

    def __post_init__(self) -> None:
        if not self.key or not isinstance(self.fields.get("kind"), str):
            raise ValueError("a watch record needs a key and a kind")
        if not all(isinstance(v, _SCALARS) for v in self.fields.values()):
            raise ValueError("a watch record's fields are flat scalars")


#: A read: the source's records, its text when it has no records, or None when it failed.
WatchContent = Sequence[WatchRecord] | str | None
WatchReader = Callable[[str], Awaitable[WatchContent]]


@dataclass(frozen=True, slots=True)
class WatchKind:
    """A watch kind's reader, the time between its cycles and its reads per cycle."""

    read: WatchReader
    every: timedelta
    limit: int


@dataclass(frozen=True, slots=True)
class WatchChange:
    """A record new or changed since the last read; a record-less source has no key or record."""

    key: str | None
    record: Mapping[str, Scalar] | None
    digest: str


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def diff(
    content: Sequence[WatchRecord] | str, seen: Mapping[str, str] | None,
) -> tuple[dict[str, str], tuple[WatchChange, ...]]:
    """The read's digest per record key, and the records new or changed against `seen`.

    `seen` is None before the first read, which sets the baseline and changes nothing.
    """
    found: tuple[WatchChange, ...]
    if isinstance(content, str):
        found = (WatchChange(None, None, sha256(content.encode()).hexdigest()),)
        state = {WHOLE: found[0].digest}
    else:
        latest = {record.key: record for record in content}
        found = tuple(
            WatchChange(key, dict(record.fields), _digest(dict(record.fields)))
            for key, record in latest.items()
        )
        # The whole read's digest marks that a read happened, even one that listed nothing.
        state = {WHOLE: _digest(sorted((c.key, c.digest) for c in found))}
        state.update({str(c.key): c.digest for c in found})
    if seen is None:
        return state, ()
    return state, tuple(c for c in found if seen.get(c.key or WHOLE) != c.digest)


class WatchAttempt(Protocol):
    @property
    def key(self) -> WatchKey: ...

    @property
    def reference(self) -> SourceReference: ...

    async def seen(self) -> Mapping[str, str] | None: ...

    async def failed(self, at: datetime) -> None: ...

    async def record(
        self, state: Mapping[str, str], changes: Sequence[WatchChange], at: datetime,
        records: Mapping[str, Mapping[str, Scalar]],
    ) -> None:
        """Keep `state` and each key's `records` as the baseline; write `changes` as items, each
        with its key's record from the read before."""


class WatchStore(Protocol):
    def next(
        self, kind: str, after: WatchKey | None, unit: str | None = None,
    ) -> AbstractAsyncContextManager[WatchAttempt | None]: ...


class WatchPoller:
    def __init__(
        self,
        store: WatchStore,
        kinds: Mapping[str, WatchKind],
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._kinds = kinds
        self._clock = clock
        self._due: dict[str, datetime] = {}
        self._after: dict[str, WatchKey] = {}

    async def run_once(self, *, unit: str | None = None) -> None:
        for name, kind in self._kinds.items():
            at = self._clock()
            if (due := self._due.get(name)) is not None and at < due:
                continue
            self._due[name] = at + kind.every
            await self._cycle(name, kind, unit)

    async def _cycle(self, name: str, kind: WatchKind, unit: str | None) -> None:
        visited: set[WatchKey] = set()
        for _ in range(kind.limit):
            async with self._store.next(name, self._after.get(name), unit) as attempt:
                if attempt is None or attempt.key in visited:
                    return
                visited.add(attempt.key)
                content = await kind.read(attempt.reference.value)
                if content is None:
                    await attempt.failed(self._clock())
                else:
                    state, changes = diff(content, await attempt.seen())
                    records = {} if isinstance(content, str) else {
                        r.key: dict(r.fields) for r in content}
                    await attempt.record(state, changes, self._clock(), records)
            self._after[name] = attempt.key
