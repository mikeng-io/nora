"""Room observations as a replayed pass would have known them: received by its instant."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nora.domain.observations import ObservationHead, SourceScope, StoredObservation

#: Newest rows read for the boundary and for the objects touched by then.
_SCAN = 1000


@dataclass(frozen=True)
class ObservationsAsOf:
    """Every read stops at the newest observation received by `at_ms()`; writes pass through."""

    store: Any
    at_ms: Callable[[], int]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)

    async def _seen(self, scope: SourceScope) -> list[StoredObservation]:
        return await self.store.recent(scope=scope, limit=_SCAN, before_ms=self.at_ms())

    async def _through(self, scope: SourceScope) -> int:
        return max((r.id for r in await self._seen(scope)), default=0)

    async def _fold(
        self, scope: SourceScope, kind: str, object_ref: str, through: int,
    ) -> ObservationHead | None:
        if through <= 0:
            return None
        head, partial = await self.store.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=through)
        # A fold cut short cannot establish the state at the boundary.
        return None if partial else head

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        return await self._fold(scope, kind, object_ref, await self._through(scope))

    async def heads(
        self, *, scope: SourceScope, kind: str | None = None, limit: int = 100,
    ) -> list[ObservationHead]:
        seen = await self._seen(scope)
        through = max((r.id for r in seen), default=0)
        # Newest touch first, as the store's own page orders its heads.
        touched = dict.fromkeys(
            (r.observation.object_kind, r.observation.object_ref) for r in seen
            if kind is None or r.observation.object_kind == kind)
        out: list[ObservationHead] = []
        for object_kind, object_ref in touched:
            if len(out) >= max(limit, 0):
                break
            if (head := await self._fold(scope, object_kind, object_ref, through)) is not None:
                out.append(head)
        return out

    async def head_for_handle(
        self, *, scope: SourceScope, handle: str,
    ) -> ObservationHead | None:
        found = await self.store.head_for_handle(scope=scope, handle=handle)
        if found is None:
            return None
        return await self.current(scope=scope, kind=found.kind, object_ref=found.object_ref)

    async def history(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        after_id: int = 0, limit: int = 1000,
    ) -> list[StoredObservation]:
        through = await self._through(scope)
        rows = await self.store.history(
            scope=scope, kind=kind, object_ref=object_ref, after_id=after_id, limit=limit)
        return [r for r in rows if r.id <= through]

    async def as_of(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        through_id: int, limit: int = 1000,
    ) -> tuple[ObservationHead | None, bool]:
        through = min(through_id, await self._through(scope))
        return await self.store.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=through, limit=limit)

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
        through = await self._through(scope)
        return [r for r in await self.store.by_ids(scope=scope, ids=ids, limit=limit)
                if r.id <= through]

    async def unresolved_targets(
        self, *, scope: SourceScope, limit: int = 200,
    ) -> list[StoredObservation]:
        through = await self._through(scope)
        return [r for r in await self.store.unresolved_targets(scope=scope, limit=limit)
                if r.id <= through]
