"""Route declaration for the `system` `queues` collection: the platforms' durable work queues.

One item per bridged platform."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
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
from nora.domain.values import now_utc
from nora.platform.bridge.inspection import QueueInspection
from nora.web.v1 import CollectionRoute

_INSTALLATION_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_SOURCE = "bridge.queues"

SectionState = Literal["ok", "unavailable"]


class QueueWork(BaseModel):
    """The durable obligations recorded in Postgres. Unmeasured values are null, never empty."""

    state: SectionState
    deferred: dict[str, int] | None = None
    retained: dict[str, int] | None = None
    uncertain_actions: int | None = None
    oldest_due_seconds: float | None = None


class QueueItem(BaseModel):
    """One platform's durable work queue."""

    id: str
    work: QueueWork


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
    if item.work.state == "unavailable":
        return (f"{_SOURCE}.{item.id}.work",)
    return ()


def queues_route(
    *, runtime: BridgeRuntime, clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[QueueItem]:
    """Declare the `system` `queues` collection and one-item read route. A runtime with no
    inspector is `unavailable`."""

    async def _measure() -> tuple[datetime, tuple[QueueItem, ...]]:
        observed_at = clock()
        inspected = await runtime.inspect_queues()
        items = tuple(
            QueueItem(id=platform, work=_work(found))
            for platform, found in sorted(inspected or (), key=lambda row: row[0])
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
        if len(failed) == len(items):  # nothing measured anywhere, or nothing to measure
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
        if failed:
            return _unavailable(observed_at, failed)
        return Read(
            outcome=ReadOutcome.OK, payload=item, observed_at=observed_at,
            source=_SOURCE, scope=_INSTALLATION_SCOPE,
            failed_sources=failed, complete=True,
        )

    return CollectionRoute(
        contract=ContractName.SYSTEM,
        collection="queues",
        stable_name="queues",
        summary="List each bridged platform's durable work queue.",
        item_type=QueueItem,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=_list_queues,
        item_handler=_get_queue,
    )
