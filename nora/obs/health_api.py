"""Route declaration for the `system` `health` collection on Nora's API."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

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
from nora.obs.health import HealthMeasurement, PartState, measure_health
from nora.web.v1 import CollectionRoute

_INSTALLATION_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_HEALTH_SOURCE = "obs.health"


class HealthPart(BaseModel):
    """Sanitized status of one installation part: no account, handle, path or free text."""

    id: str
    state: PartState
    last_event_age_seconds: float | None = None
    #: How many of a platform's events were set aside, by its bridge or from the queue, and the
    #: oldest's age.
    set_aside: int | None = None
    set_aside_oldest_seconds: float | None = None


def _parts_from_measurement(measurement: HealthMeasurement) -> tuple[HealthPart, ...]:
    """Project measured installation parts into sorted sanitized HealthPart items."""
    parts = [
        HealthPart(
            id=f"platform.{plat.name}",
            state=plat.part_state,
            last_event_age_seconds=plat.last_event_age_seconds,
            set_aside=plat.set_aside,
            set_aside_oldest_seconds=plat.set_aside_oldest_seconds,
        )
        for plat in measurement.platforms
    ]
    parts.append(HealthPart(id="store", state=measurement.store.part_state))
    parts.append(HealthPart(id="doctrine", state=measurement.doctrine.part_state))
    parts.sort(key=lambda item: item.id)
    return tuple(parts)


def health_route(
    *,
    adapters: Mapping[str, Any],
    store: Any,
    doctrine_store: Any,
    registry: Any = None,
    clock: Callable[[], float] = time.time,
    queue_set_aside: Callable[[], Awaitable[Mapping[str, tuple[int, float | None]]]] | None = None,
) -> CollectionRoute[HealthPart]:
    """Declare the `system` `health` collection and one-item read route. `queue_set_aside` says
    what Nora keeps of the queue, for a platform whose bridge keeps nothing itself."""

    async def _measure() -> tuple[HealthMeasurement, tuple[HealthPart, ...]]:
        measurement = await measure_health(
            adapters=adapters,
            registry=registry,
            store=store,
            doctrine_store=doctrine_store,
            clock=clock,
            include_accounts=False,
        )
        kept = await queue_set_aside() if queue_set_aside is not None else {}
        measurement = replace(measurement, platforms=tuple(
            replace(plat, set_aside=kept[plat.platform][0],
                    set_aside_oldest_seconds=kept[plat.platform][1])
            if plat.set_aside is None and plat.platform in kept else plat
            for plat in measurement.platforms))
        return measurement, _parts_from_measurement(measurement)

    async def _list_health(_request: ReadRequest) -> Read[Page[HealthPart]]:
        measurement, parts = await _measure()
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=parts, order="id", next_cursor=None, complete=True),
            observed_at=measurement.observed_at,
            source=_HEALTH_SOURCE,
            scope=_INSTALLATION_SCOPE,
        )

    async def _get_health(request: ReadRequest) -> Read[HealthPart]:
        measurement, parts = await _measure()
        matched = next((part for part in parts if part.id == request.item_id), None)
        if matched is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=measurement.observed_at,
                source=_HEALTH_SOURCE,
                scope=_INSTALLATION_SCOPE,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=matched,
            observed_at=measurement.observed_at,
            source=_HEALTH_SOURCE,
            scope=_INSTALLATION_SCOPE,
        )

    return CollectionRoute(
        contract=ContractName.SYSTEM,
        collection="health",
        stable_name="health",
        summary="List how each part of the process that is asked is doing.",
        item_name="part of the process",
        item_type=HealthPart,
        callers=frozenset({CallerKind.OPERATOR}),
        list_handler=_list_health,
        item_handler=_get_health,
    )
