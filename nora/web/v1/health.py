"""`system` `health` as every process of Nora's serves it for itself: its parts, measured when it
is asked."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    PartState,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)

from .routes import CollectionRoute

_INSTALLATION_SCOPE = Scope(kind=ScopeKind.INSTALLATION)


class HealthPart(BaseModel):
    """Sanitized status of one installation part: no account, handle, path or free text."""

    id: str
    state: PartState
    reason: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_]*$",
        description="Why it is not well, in one word of the part's own.")
    last_event_age_seconds: float | None = None
    #: How many of a platform's events were set aside, by its bridge or from the queue, and the
    #: oldest's age.
    set_aside: int | None = None
    set_aside_oldest_seconds: float | None = None


MeasureHealth = Callable[[], Awaitable[tuple[datetime, Sequence[HealthPart]]]]
"""When the parts were measured, and each of them. One that raises is answered `unavailable`."""


def measured_health_route(
    measure: MeasureHealth, *, source: str,
    callers: frozenset[CallerKind] = frozenset({CallerKind.SERVICE, CallerKind.OPERATOR}),
) -> CollectionRoute[HealthPart]:
    """Declare the `system` `health` collection and one-item read over one process's own parts."""

    def _read(observed_at: datetime, outcome: ReadOutcome, payload: Any) -> Read[Any]:
        return Read(outcome=outcome, payload=payload, observed_at=observed_at, source=source,
                    scope=_INSTALLATION_SCOPE)

    async def _list(_request: ReadRequest) -> Read[Page[HealthPart]]:
        observed_at, parts = await measure()
        items = tuple(sorted(parts, key=lambda part: part.id))
        return _read(observed_at, ReadOutcome.OK, Page(items=items, order="id"))

    async def _get(request: ReadRequest) -> Read[HealthPart]:
        observed_at, parts = await measure()
        found = next((part for part in parts if part.id == request.item_id), None)
        outcome = ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK
        return _read(observed_at, outcome, found)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="health", stable_name="health",
        summary="List how each part of the process that is asked is doing.",
        item_name="part of the process",
        item_type=HealthPart, callers=callers, list_handler=_list, item_handler=_get)
