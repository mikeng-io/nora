"""Room observations as a replayed pass would have known them: occurred and received by its
instant, bounded by the store before it folds, selects or pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from nora.domain.observation_fold import ObservationHead, StoredObservation
from nora.domain.observations import SourceScope

#: Reads the store bounds itself when given `before_ms`; called through to the store.
_BOUNDED = frozenset({"heads", "head_for_handle", "history", "as_of", "by_ids"})


@dataclass(frozen=True)
class ObservationsAsOf:
    """Every read passes `before_ms=at_ms()` to the store; writes pass through."""

    store: Any
    at_ms: Callable[[], int]

    def __getattr__(self, name: str) -> Any:
        read = getattr(self.store, name)
        return partial(read, before_ms=self.at_ms()) if name in _BOUNDED else read

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        head, cut = await self.store.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=None,
            before_ms=self.at_ms())
        # A fold cut short cannot establish the state at the boundary.
        return None if cut else head

    async def recent(
        self, *, scope: SourceScope, since_ms: int = 0, limit: int = 50,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        at = self.at_ms()
        return await self.store.recent(
            scope=scope, since_ms=since_ms, limit=limit,
            before_ms=at if before_ms is None else min(before_ms, at))
