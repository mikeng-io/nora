"""Use case for `intake` `stop`: the one person an intention is owed to ends it, or the person
an alert is about.

Whether they may is read as the threads read reads it, under the member authority, so what
they cannot see and what does not exist answer alike (docs/design/web/threads.md)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    NotVisible,
    ReleaseGuard,
    Unsettled,
    now_utc,
)
from nora.memory.app.intake import Answer, RecordedOperations
from nora.memory.app.member_reads import MemberAccess, MemberGraph, read_twice
from nora.memory.app.threads import THREAD_BUDGET, Walk, reach_anchor
from nora.memory.domain.operations import (
    MemoryOperationIn,
    MemoryOperations,
    StopRefusal,
    ThreadStopping,
)
from nora.memory.domain.query_engine import GraphRow, MemberGraphRead
from nora.memory.domain.threads import parse_address, stop_refusal

#: Times a stop is decided again because Nora revised the intention while it was asked for.
_DECISIONS = 3


class ThreadStops(RecordedOperations):
    """Stop what a thread is about once per id, with no model: it is over when recorded."""

    def __init__(
        self,
        *,
        store: MemoryOperations,
        stopping: ThreadStopping,
        graph: MemberGraph,
        bindings: BindingStore,
        viewer_access: MemberAccess,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(store=store, clock=clock, read_timeout=read_timeout)
        self._stopping = stopping
        self._graph = graph
        self._viewer_access = viewer_access
        # A stop answers no text and no name: nothing passes this screen.
        self._guard = ReleaseGuard(
            source="intake.stop", bindings=bindings, screen=lambda _text: "withheld", clock=clock,
        )

    async def stop(
        self, *, actor: str, operation_id: UUID, unit: str, thread: str,
    ) -> Answer:
        """End the intention `thread` is about, or say why not; a repeat answers its record."""

        async def _effect(op: MemoryOperationIn, observed_at: datetime) -> Answer:
            for _ in range(_DECISIONS):
                row, refusal = await self._decide(actor, unit, thread)
                if row is None or refusal is not None:
                    return await self._reject(op, refusal or "no_such_thread", observed_at)
                written = await self._stopping.stop(
                    op, intention=row.graph_id, owed_to=str((row.image or {})["owed_to"]),
                    at=observed_at,
                )
                if isinstance(written, str):
                    return await self._reject(op, written, observed_at)
                if written.status != "gone":
                    return self._from_write(written, op, observed_at)
            raise Unsettled

        return await self._once(
            actor=actor, operation_id=operation_id, kind="stop", unit=unit, subject=thread,
            effect=_effect,
        )

    async def _decide(
        self, actor: str, unit: str, thread: str,
    ) -> tuple[GraphRow | None, StopRefusal | None]:
        """The row to end, or why not. Access is asked with the read and again after it."""
        address = parse_address(thread)
        if address is None or address[0] != unit:
            return None, "no_such_thread"

        async def _work(read: MemberGraphRead) -> tuple[GraphRow, StopRefusal | None]:
            row = await reach_anchor(
                read, Walk(), address[1], self._guard.read_clock())
            return row, stop_refusal(row, read.scope.viewer_ids)

        try:
            decided, _ = await read_twice(
                self._graph, self._guard, self._viewer_access, self._read_timeout,
                THREAD_BUDGET, actor, unit, _work, lambda _found: (),
            )
        except NotVisible:
            return None, "no_such_thread"
        return decided
