"""Share one quote window so tag and fire turns apply the same margin and cap. A tag names its
triggering quote but a background turn must inspect quotes in the transcript because no single
message prompted it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from nora.domain.models import Quote, TranscriptRow
from nora.domain.ports import RecordStore

log = logging.getLogger("nora.domain.quote_window")


def first_by_ts(rows: Iterable[TranscriptRow]) -> dict[int, TranscriptRow]:
    """Choose the first row for equal timestamps because last-write wins can point the quote and
    its row number at different messages.
    """
    out: dict[int, TranscriptRow] = {}
    for row in rows:
        out.setdefault(row.ts, row)
    return out


async def nothing_closed(platform: str, conversation_id: str) -> frozenset[int]:
    return frozenset()


class QuoteWindow:
    """See module docstring. Construct ONCE per process
    (`nora.app.composition.build_dependencies`); share the instance with
    every transcript-reading collaborator that needs it, as `MediaJoin` is."""

    def __init__(
        self,
        *,
        record_store: RecordStore,
        metrics: Any,
        quote_margin: int = 10,
        quote_window_multiplier: int = 3,
    ) -> None:
        self._record_store = record_store
        self._metrics = metrics
        self._quote_margin = quote_margin
        self._quote_window_multiplier = quote_window_multiplier
        #: The ids of a room's lines that are closed to somebody in it, by platform and room; set
        #: by whoever can tell who is there. A read of it that fails leaves the window empty.
        self.closed: Callable[[str, str], Awaitable[frozenset[int]]] = nothing_closed

    async def recent_for_quote(
        self,
        *,
        conversation_id: str,
        context_window: int,
        quote: Quote | None,
        platform: str,
        stage: str,
        as_of_ms: int | None = None,
    ) -> tuple[TranscriptRow, ...]:
        """Check the triggering quote before fetching so an in-window quote costs one read.
        Label failures separately because tag and fire readers have distinct error series.
        `as_of_ms` bounds the depth too, or later rows push a reachable quote past the cap."""
        limit = context_window
        if quote is not None:
            limit = await self._grown_limit(
                conversation_id=conversation_id, context_window=context_window,
                quoted_ts=quote.quoted_ts, as_of_ms=as_of_ms,
            )
        return await self._fetch(conversation_id, limit, platform, stage, as_of_ms)

    async def recent_for_window(
        self,
        *,
        conversation_id: str,
        context_window: int,
        platform: str,
        stage: str,
        as_of_ms: int | None = None,
    ) -> tuple[TranscriptRow, ...]:
        """Fetch first because a fire turn has no single triggering message. Chase only the
        latest unresolved quote, one hop. `as_of_ms` stops the read at the pass clock.
        """
        base = await self._fetch(conversation_id, context_window, platform, stage, as_of_ms)
        if not base:
            return base
        seen_ts = {row.ts for row in base}
        unresolved_ts = [
            row.quoted_ts for row in base
            if row.quoted_ts is not None and row.quoted_ts not in seen_ts
        ]
        if not unresolved_ts:
            return base
        limit = await self._grown_limit(
            conversation_id=conversation_id, context_window=context_window,
            # Production's pass clock is the wall clock, and its depth has always counted
            # every stored row; only the called turn's replay clock bounds depth.
            quoted_ts=unresolved_ts[-1], as_of_ms=None,
        )
        if limit == context_window:
            return base
        return await self._fetch(conversation_id, limit, platform, stage, as_of_ms)

    async def _grown_limit(
        self, *, conversation_id: str, context_window: int, quoted_ts: int,
        as_of_ms: int | None,
    ) -> int:
        """Extend only for a reachable quote within the cap, otherwise retain the normal window."""
        try:
            depth = await self._record_store.depth_to(
                conversation_id=conversation_id, ts=quoted_ts, as_of_ms=as_of_ms,
            )
        except Exception:
            log.exception("quote depth lookup failed; using the plain window")
            depth = None
        if depth is None or depth <= context_window:
            return context_window
        wanted = depth + self._quote_margin
        cap = context_window * self._quote_window_multiplier
        return wanted if wanted <= cap else context_window

    async def _fetch(
        self, conversation_id: str, limit: int, platform: str, stage: str,
        as_of_ms: int | None = None,
    ) -> tuple[TranscriptRow, ...]:
        try:
            closed = await self.closed(platform, conversation_id)
            rows = await self._record_store.recent(
                conversation_id=conversation_id, limit=limit + len(closed), as_of_ms=as_of_ms,
            )
            return tuple([row for row in rows if row.id not in closed][-limit:])
        except Exception:
            log.exception("context collection failed; continuing with an empty transcript")
            self._metrics.inc("nora_errors_total", stage=stage, platform=platform)
            return ()
