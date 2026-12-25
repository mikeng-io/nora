"""Route declaration for the `system` `queues` collection: the platforms' inbound queues.

One item per platform. A stream name carries the account, so it never leaves here."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from nora.app.bridge_queue import BridgeRuntime
from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.platform.bridge.inspection import QueueInspection
from nora.web.v1 import CollectionRoute

_INSTALLATION_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_SOURCE = "bridge.queues"

SectionState = Literal["ok", "unavailable"]


class QueueInbound(BaseModel):
    """The stream not yet taken into the store. Unmeasured values are null, never zero."""

    state: SectionState
    waiting: int | None = None
    waiting_oldest_seconds: float | None = None
    pending: int | None = None
    pending_oldest_seconds: float | None = None


class QueueWork(BaseModel):
    """The durable obligations taken from the stream. Unmeasured values are null, never empty."""

    state: SectionState
    deferred: dict[str, int] | None = None
    retained: dict[str, int] | None = None
    uncertain_actions: int | None = None
    oldest_due_seconds: float | None = None


class QueueItem(BaseModel):
    """One platform's queue, in two sections measured apart."""

    id: str
    inbound: QueueInbound
    work: QueueWork


def _seconds(millis: int | None) -> float | None:
    return None if millis is None else millis / 1000


def _inbound(inspection: QueueInspection) -> QueueInbound:
    # One stream per inspection. A torn or capped scan is a lower bound, so it is not a count.
    stream = inspection.streams[0]
    if stream.error or not stream.coherent or stream.truncated:
        return QueueInbound(state="unavailable")
    return QueueInbound(
        state="ok",
        waiting=stream.waiting,
        waiting_oldest_seconds=_seconds(stream.waiting_oldest_ms),
        pending=stream.pending,
        pending_oldest_seconds=_seconds(stream.pending_oldest_ms),
    )


def _work(inspection: QueueInspection) -> QueueWork:
    if inspection.db_status != "ok":
        return QueueWork(state="unavailable")
    return QueueWork(
        state="ok",
        deferred=inspection.deferred,
        retained=inspection.retained,
        uncertain_actions=inspection.uncertain_actions,
        oldest_due_seconds=inspection.oldest_due_seconds,
    )


def _unmeasured(item: QueueItem) -> tuple[str, ...]:
    return tuple(
        f"{_SOURCE}.{item.id}.{name}"
        for name, section in (("inbound", item.inbound), ("work", item.work))
        if section.state == "unavailable"
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


def queues_route(
    *, runtime: BridgeRuntime, clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[QueueItem]:
    """Declare the `system` `queues` collection and one-item read route. A runtime with no
    inspector is `unavailable`."""

    async def _measure() -> tuple[datetime, tuple[QueueItem, ...]]:
        observed_at = clock()
        inspected = await runtime.inspect_queues()
        items = tuple(
            QueueItem(id=platform, inbound=_inbound(found), work=_work(found))
            for platform, _stream, found in sorted(inspected or (), key=lambda row: row[0])
        )
        return observed_at, items

    def _unavailable(observed_at: datetime, failed: tuple[str, ...]) -> Read[Any]:
        return Read(
            outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
            source=_SOURCE, scope=_INSTALLATION_SCOPE, failed_sources=failed, complete=False,
        )

    async def _list_queues(_request: ReadRequest) -> Read[Page[QueueItem]]:
        observed_at, items = await _measure()
        failed = tuple(name for item in items for name in _unmeasured(item))
        if len(failed) == 2 * len(items):  # nothing measured anywhere, or nothing to measure
            return _unavailable(observed_at, failed or (_SOURCE,))
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="id", next_cursor=None, complete=True),
            observed_at=observed_at, source=_SOURCE, scope=_INSTALLATION_SCOPE,
            failed_sources=failed, complete=not failed,
        )

    async def _get_queue(request: ReadRequest) -> Read[QueueItem]:
        observed_at, items = await _measure()
        if not items:
            return _unavailable(observed_at, (_SOURCE,))
        item = next((found for found in items if found.id == request.item_id), None)
        if item is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_INSTALLATION_SCOPE,
            )
        failed = _unmeasured(item)
        if len(failed) == 2:
            return _unavailable(observed_at, failed)
        return Read(
            outcome=ReadOutcome.OK, payload=item, observed_at=observed_at,
            source=_SOURCE, scope=_INSTALLATION_SCOPE,
            failed_sources=failed, complete=not failed,
        )

    return CollectionRoute(
        contract=ContractName.SYSTEM,
        collection="queues",
        stable_name="queues",
        summary="List each platform's queue, with what came in and what is being worked on.",
        item_type=QueueItem,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=_list_queues,
        item_handler=_get_queue,
    )
