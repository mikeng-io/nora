"""Look up where the plans take place, one plan at a time, while no reflection pass runs."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from time import monotonic

from nora.domain.models import PersonRef
from nora.memory.wire import SqlPlansToPlace

log = logging.getLogger(__name__)

#: The latitude and longitude of the one public place of a name, given what to search for; None
#: for none or several. Raises OSError when the search does not answer.
PlaceSearch = Callable[[str, str], Awaitable[tuple[float, float] | None]]
#: Between two looks, and after a search that did not answer.
_IDLE_SECONDS, _AWAY_SECONDS = 60.0, 1800.0


class PlanPlaces:
    """A search that holds the name of somebody known is not made: no such name leaves."""

    def __init__(
        self, plans: SqlPlansToPlace, search: PlaceSearch, known: Callable[[], Iterable[PersonRef]],
        *, mono: Callable[[], float] = monotonic,
    ) -> None:
        self._plans, self._search, self._known = plans, search, known
        self._mono = mono
        self._task: asyncio.Task[None] | None = None
        self._not_before = 0.0

    def poll(self) -> None:
        if self._task is None and self._mono() >= self._not_before:
            self._task = asyncio.create_task(self._look())

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()

    async def drain(self) -> None:
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _look(self) -> None:
        wait = _IDLE_SECONDS
        try:
            for plan in await self._plans.to_place(1):
                found: dict[str | None, tuple[float, float] | None] = {
                    place.search: await self._found(place.name, place.search)
                    for place in plan.places
                    if place.search and not place.looked_up and place.place_id is None}
                await self._plans.keep(plan.unit, plan.id, found)
        except OSError as exc:
            log.warning("a plan's place could not be looked up: %s", type(exc).__name__)
            wait = _AWAY_SECONDS
        except Exception:
            log.exception("looking up the place of a plan failed")
            wait = _AWAY_SECONDS
        finally:
            self._not_before = self._mono() + wait
            self._task = None

    async def _found(self, name: str, search: str) -> tuple[float, float] | None:
        if _names_somebody(f"{name} {search}".casefold(), self._known()):
            return None
        return await self._search(name, search)


def _names_somebody(said: str, known: Iterable[PersonRef]) -> bool:
    """A name in letters counts as words of its own, for "may" is in many a place's name."""
    names = {name.casefold() for person in known for name in (
        person.name, person.first_name, person.last_name, *person.aliases) if name}
    return any(re.search(rf"\b{re.escape(name)}\b", said) if name.isascii() else name in said
               for name in names if len(name) > 1)
