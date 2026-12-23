"""Find the saved place a name is, among those a room may be told of."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.app.events import PlaceNames

log = logging.getLogger("nora.memory.event_places")


@dataclass(frozen=True, slots=True)
class RoomPlaceNames:
    """Location's lookup of a name, given the circles that hold everyone in the room."""

    identity: AdmissionIdentity
    names: PlaceNames

    async def named(
        self, unit: str, room: str | None, names: tuple[str, ...],
    ) -> Mapping[str, tuple[str, str]]:
        """A name that cannot be looked up keeps standing as a name alone."""
        try:
            circles = await self.identity.circles_around(unit, room) if room else {}
            return await self.names(unit, circles, names)
        except Exception as exc:  # noqa: BLE001 — the event stands without; names no place
            log.warning("saved places could not be read for an event: %s", type(exc).__name__)
            return {}
