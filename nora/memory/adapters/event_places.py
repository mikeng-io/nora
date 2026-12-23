"""Find the saved place a name is, among the circles that hold everyone in a room."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.presence import PresenceStore
from nora.memory.app.admission_identity import AdmissionIdentity

log = logging.getLogger("nora.memory.event_places")


class SqlSavedPlaceNames:
    def __init__(self, engine: AsyncEngine, identity: AdmissionIdentity) -> None:
        self._identity = identity
        self._places = PresenceStore(
            engine, registration=engine.get_execution_options().get("item_registration"))

    async def named(
        self, unit: str, room: str | None, names: tuple[str, ...],
    ) -> Mapping[str, tuple[str, str]]:
        """A name that cannot be looked up keeps standing as a name alone."""
        found: dict[str, set[tuple[str, str]]] = {}
        try:
            for circle in await self._identity.circles_around(unit, room) if room else ():
                for place in await self._places.places_for(circle_id=circle, unit=unit):
                    found.setdefault(_folded(place.name), set()).add((circle, place.place_id))
        except Exception as exc:  # noqa: BLE001 — the event stands without; names no place
            log.warning("saved places could not be read for an event: %s", type(exc).__name__)
            return {}
        return {name: next(iter(places)) for name in names
                if len(places := found.get(_folded(name), set())) == 1}


def _folded(name: str | None) -> str:
    return " ".join((name or "").split()).casefold()
