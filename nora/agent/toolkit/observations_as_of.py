"""Room observations as a replayed pass would have known them: occurred and received by its
instant, bounded by the store before it folds, selects or pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nora.domain.observations import ObservationHead, SourceScope, StoredObservation


@dataclass(frozen=True)
class ObservationsAsOf:
    """Every read passes `before_ms=at_ms()` to the store; writes pass through."""

    store: Any
    at_ms: Callable[[], int]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        head, partial = await self.store.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=None,
            before_ms=self.at_ms())
        # A fold cut short cannot establish the state at the boundary.
        return None if partial else head

    async def heads(
        self, *, scope: SourceScope, kind: str | None = None, limit: int = 100,
    ) -> list[ObservationHead]:
        return await self.store.heads(scope=scope, kind=kind, limit=limit, before_ms=self.at_ms())

    async def head_for_handle(
        self, *, scope: SourceScope, handle: str,
    ) -> ObservationHead | None:
        return await self.store.head_for_handle(scope=scope, handle=handle,
                                                before_ms=self.at_ms())

    async def history(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        after_id: int = 0, limit: int = 1000,
    ) -> list[StoredObservation]:
        return await self.store.history(
            scope=scope, kind=kind, object_ref=object_ref, after_id=after_id, limit=limit,
            before_ms=self.at_ms())

    async def as_of(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        through_id: int | None, limit: int = 1000,
    ) -> tuple[ObservationHead | None, bool]:
        return await self.store.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=through_id, limit=limit,
            before_ms=self.at_ms())

    async def recent(
        self, *, scope: SourceScope, since_ms: int = 0, limit: int = 50,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        at = self.at_ms()
        return await self.store.recent(
            scope=scope, since_ms=since_ms, limit=limit,
            before_ms=at if before_ms is None else min(before_ms, at))

    async def by_ids(
        self, *, scope: SourceScope, ids: tuple[int, ...], limit: int = 200,
    ) -> list[StoredObservation]:
        return await self.store.by_ids(scope=scope, ids=ids, limit=limit, before_ms=self.at_ms())

    async def unresolved_targets(
        self, *, scope: SourceScope, limit: int = 200,
    ) -> list[StoredObservation]:
        return await self.store.unresolved_targets(scope=scope, limit=limit,
                                                   before_ms=self.at_ms())
