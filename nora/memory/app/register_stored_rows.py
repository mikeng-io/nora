"""Register the retained Record and Rollup after the graph-planes migration."""

import asyncio
from dataclasses import dataclass
from typing import Protocol

from nora.memory.domain.registration import BACKFILL_AGGREGATE_FAMILIES, BACKFILL_ITEM_SOURCES


@dataclass(frozen=True, slots=True)
class TableRegistration:
    registered: int
    unscoped: int
    covered: int = 0


class StoredRows(Protocol):
    async def register_pointers(self) -> None: ...
    async def register_table(
        self, name: str, *, batch_size: int, skip_locked: bool = False,
    ) -> TableRegistration: ...
    async def backfill_presence_fix_units(self, *, batch_size: int) -> TableRegistration: ...
    async def validate_pairs(self) -> None: ...


#: Families whose rows register without touching each other or a shared parent, so concurrent
#: workers can take separate pages. Health samples are most of a production history.
_INDEPENDENT = frozenset({"source_health"})


class RegisterStoredRows:
    def __init__(self, store: StoredRows, *, batch_size: int = 2000, workers: int = 1) -> None:
        if batch_size < 1:
            raise ValueError("batch size must be positive")
        if workers < 1:
            raise ValueError("workers must be positive")
        self._store = store
        self._batch_size = batch_size
        self._workers = workers

    async def _register(self, name: str) -> TableRegistration:
        if name not in _INDEPENDENT or self._workers == 1:
            return await self._store.register_table(name, batch_size=self._batch_size)
        settled = await asyncio.gather(*(
            self._store.register_table(name, batch_size=self._batch_size, skip_locked=True)
            for _ in range(self._workers)
        ), return_exceptions=True)
        # A page a failed worker rolled back is behind every cursor: the plain pass takes it once
        # all settle and counts unscoped rows once. The failure is raised after it; batches that
        # worker committed stay registered.
        sweep = await self._store.register_table(name, batch_size=self._batch_size)
        if failed := next((r for r in settled if isinstance(r, BaseException)), None):
            raise failed
        shared = [r for r in settled if isinstance(r, TableRegistration)]
        return TableRegistration(
            sum(r.registered for r in shared) + sweep.registered, sweep.unscoped,
            sum(r.covered for r in shared) + sweep.covered,
        )

    async def run(self) -> dict[str, TableRegistration]:
        # Parents are registered before dependent evidence or buckets.
        items = (
            "messages", "message_edit", "message_reaction", "message_delete",
            "fetched_pages", "social_poll", "social_item",
            "social_item_count", "social_item_state", "platform_observation", "source_health",
        )
        aggregates = (
            "presence_stays", "presence_trips", "presence_derived_places", "presence_corridors",
            "presence_occupancy", "presence_place_rhythm", "rollup_colocation", "rollup_outing",
            "rollup_response", "rollup_tie", "rollup_daybook", "presence_places",
            "platform_object_state",
        )
        if (
            set(items) != set(BACKFILL_ITEM_SOURCES)
            or set(aggregates) != set(BACKFILL_AGGREGATE_FAMILIES)
        ):
            raise RuntimeError("stored-row registration order does not cover its declared tables")
        await self._store.register_pointers()
        counts = {
            name: await self._register(name) for name in (*items, *aggregates)
        }
        counts["presence_fixes"] = await self._store.backfill_presence_fix_units(
            batch_size=self._batch_size,
        )
        await self._store.validate_pairs()
        return counts
