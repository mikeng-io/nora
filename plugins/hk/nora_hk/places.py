"""One public place by its name and town, from the government's map search.

The answers are the government's, from the Common Spatial Data Infrastructure: free to keep and to
show on any map with the source named."""

from __future__ import annotations

import math
from typing import Any

import aiohttp

from .grid import from_grid

#: One venue may be listed at its gate and at its counter.
SAME_PLACE_METRES = 150.0


class HKGovPlaceSearch:
    def __init__(self, *, url: str, timeout_seconds: float) -> None:
        self._url, self._timeout = url, aiohttp.ClientTimeout(total=timeout_seconds)

    async def __call__(self, name: str, search: str) -> tuple[float, float] | None:
        """The one place of that name in that town; None for none or several, and for a name with
        no town, which may be an area or have a namesake. Raises OSError when nothing answers."""
        # The search reads "Cedar BBQ" as two words and does not find "CEDARBBQ" by them.
        for asked in dict.fromkeys((search, search.replace(name, "".join(name.split())))):
            if (point := _one_place(await self._found(asked), name, search)) is not None:
                return point
        return None

    async def _found(self, asked: str) -> Any:
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.get(self._url, params={"q": asked},
                            headers={"Accept": "application/json"}) as response,
            ):
                response.raise_for_status()
                return await response.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
            raise OSError(f"the map search did not answer: {type(exc).__name__}") from exc


def _one_place(found: Any, name: str, search: str) -> tuple[float, float] | None:
    called = _key(name)
    words = (_key(word).replace(called, "") for word in search.split())
    town = [word for word in words if word not in called]
    if not called or not town:
        return None
    fits, exact = [], []
    for row in found if isinstance(found, list) else ():
        names = [_key(row.get(field)) for field in ("nameZH", "nameEN")]
        about = "".join(names) + "".join(_key(row.get(field)) for field in (
            "addressZH", "addressEN", "districtZH", "districtEN"))
        if any(called in one for one in names) and all(word in about for word in town):
            at = float(row["x"]), float(row["y"])
            fits.append(at)
            if called in names:
                exact.append(at)
    fits = exact or fits
    if not fits or any(math.dist(fits[0], at) > SAME_PLACE_METRES for at in fits):
        return None
    return from_grid(*fits[0])


def _key(said: object) -> str:
    return "".join(c for c in str(said or "").casefold() if c.isalnum())
