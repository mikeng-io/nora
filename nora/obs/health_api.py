"""Route declaration for the `system` `health` collection on Nora's API."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.domain.api import CallerKind
from nora.domain.platform_state import NOT_SET_UP
from nora.obs.health import HealthMeasurement, measure_health
from nora.web.v1 import CollectionRoute, HealthPart, measured_health_route

_HEALTH_SOURCE = "obs.health"


def _parts_from_measurement(measurement: HealthMeasurement) -> tuple[HealthPart, ...]:
    """Project measured installation parts into sanitized HealthPart items."""
    parts = [
        HealthPart(
            id=f"platform.{plat.name}",
            state=plat.part_state,
            reason=NOT_SET_UP if plat.registry_state == NOT_SET_UP else None,
            last_event_age_seconds=plat.last_event_age_seconds,
            set_aside=plat.set_aside,
            set_aside_oldest_seconds=plat.set_aside_oldest_seconds,
        )
        for plat in measurement.platforms
    ]
    parts.append(HealthPart(id="store", state=measurement.store.part_state))
    parts.append(HealthPart(id="doctrine", state=measurement.doctrine.part_state))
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

    async def _measure() -> tuple[datetime, tuple[HealthPart, ...]]:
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
        return measurement.observed_at, _parts_from_measurement(measurement)

    return measured_health_route(
        _measure, source=_HEALTH_SOURCE, callers=frozenset({CallerKind.OPERATOR}))
