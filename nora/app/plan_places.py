"""Look up where the plans take place, one plan at a time, while no reflection pass runs."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from time import monotonic

from nora.domain.models import PersonRef
from nora.memory.wire import SqlPlansToPlace

log = logging.getLogger(__name__)

#: The latitude and longitude of the one public place of a name in a town; None for none or
#: several. Raises OSError when the search does not answer.
PlaceSearch = Callable[[str, str], Awaitable[tuple[float, float] | None]]
#: Between two looks, and after a search that did not answer.
_IDLE_SECONDS, _AWAY_SECONDS = 60.0, 1800.0
_TOWN_MAX = 40


class PlanPlaces:
    """Only a place's name and its town leave, and neither where they hold the name of somebody
    known. A plan that could not be looked up waits until the others had their turn."""

    def __init__(
        self, plans: SqlPlansToPlace, search: PlaceSearch, known: Callable[[], Iterable[PersonRef]],
        *, mono: Callable[[], float] = monotonic,
    ) -> None:
        self._plans, self._search, self._known = plans, search, known
        self._mono = mono
        self._task: asyncio.Task[None] | None = None
        self._not_before = 0.0
        self._failed: set[str] = set()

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
        plan = None
        try:
            known = _names(self._known())
            if not known:  # not read yet, and then nobody could be kept out of a search
                return
            plan = next(iter(await self._plans.to_place(1, besides=self._failed)), None)
            if plan is None:
                self._failed.clear()
                return
            found: dict[str | None, tuple[float, float] | None] = {
                place.search: await self._found(place.name, place.search, known)
                for place in plan.places
                if place.search and not place.looked_up and place.place_id is None}
            await self._plans.keep(plan.unit, plan.id, found)
        except Exception as exc:
            log.warning("a plan's place could not be looked up: %s", type(exc).__name__,
                        exc_info=not isinstance(exc, OSError))
            wait = _AWAY_SECONDS
            if plan is not None:
                self._failed.add(plan.id)
        finally:
            self._not_before = self._mono() + wait
            self._task = None

    async def _found(
        self, name: str, search: str, known: Iterable[str],
    ) -> tuple[float, float] | None:
        town = _town(name, search)
        if town is None or _holds(f"{name} {town}".casefold(), known):
            return None
        return await self._search(name, town)


def _town(name: str, search: str) -> str | None:
    """What a search says beside the name; None where it is not a town, as a date or a sentence."""
    called = r"[\W_]*".join(re.escape(c) for c in name if c.isalnum())
    before, *after = re.split(called, search, maxsplit=1, flags=re.IGNORECASE) if called else ("",)
    town = " ".join(f"{before} {' '.join(after)}".split()).strip(" ,.-")
    fits = after and town and len(town) <= _TOWN_MAX and not re.search(r"\d", town)
    return town if fits else None


def _names(known: Iterable[PersonRef]) -> frozenset[str]:
    return frozenset(name.casefold() for person in known for name in (
        person.name, person.first_name, person.last_name, *person.aliases) if name)


def _holds(said: str, names: Iterable[str]) -> bool:
    """Whether one is said: "ada" is in "ada屋企", and "may" is not in "mayfair"."""
    return any(re.search(rf"(?<![a-zà-ɏ]){re.escape(name)}(?![a-zà-ɏ])", said)
               if name.isascii() else name in said for name in names if len(name) > 1)
