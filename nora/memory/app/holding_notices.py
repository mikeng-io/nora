"""Ask, in one question per batch, the member scope a person holds in each unit they read, for
the holdings and threads change notices."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime

from nora.domain.managed import CheckResult
from nora.memory.app.api_reads import now_utc
from nora.memory.app.member_reads import MemberAccess, MemberGraph
from nora.memory.domain.holding_notices import HoldingsView
from nora.memory.domain.member_scope import MemberScope
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime

log = logging.getLogger("nora.memory.holding_notices")

#: Minting a scope reads no row: the smallest budget, within a stream's check time.
_SCOPE_BUDGET = GraphReadBudget(
    anchors=1, candidates=1, revision_hops=1, edges=1, rows=1, seconds=4.0,
)
#: Scopes minted at once, each holding one read connection for its snapshot: every open stream
#: waits its turn here rather than for a connection someone talking with Nora needs.
MINTING = 2


class HoldingChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for the holdings feed: the member scope of
    every unit the person reads, minted by the member authority itself. A unit not answered is
    no reach."""

    def __init__(
        self, graph: MemberGraph, viewer_access: MemberAccess,
        clock: Callable[[], datetime] = now_utc, minting: int = MINTING,
    ) -> None:
        self._graph = graph
        self._viewer_access = viewer_access
        self._clock = clock
        self._minting = asyncio.Semaphore(minting)

    async def reach(self, person_id: str) -> HoldingsView | None:
        try:
            access = await self._viewer_access(person_id)
            if isinstance(access, CheckResult):
                return None
            scopes: dict[str, MemberScope] = {}
            opted_out: frozenset[str] | None = None
            for unit in sorted(access.units):
                time = GraphReadTime(self._clock())
                async with self._minting, self._graph.open_member(
                        unit, person_id, time, _SCOPE_BUDGET) as read:
                    scopes[unit] = read.scope
                    if opted_out is None:
                        opted_out = await read.opted_out()
            return HoldingsView(scopes, opted_out or frozenset())
        except Exception as exc:  # noqa: BLE001 — no answer is no reach; names no person
            log.info("holdings audience unanswered: %s", type(exc).__name__)
            return None
