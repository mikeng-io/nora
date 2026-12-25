"""One public place by its name and town, from the government's map search.

The answers are the government's, from the Common Spatial Data Infrastructure: free to keep and to
show on any map with the source named."""

from __future__ import annotations

import math
import re
from typing import Any

import aiohttp

from .grid import from_grid

#: One venue may be listed at its gate and at its counter.
SAME_PLACE_METRES = 150.0
#: What a listing says before the name: "Wi-Fi.HK Hotspot Locations: Cedar Hall".
_KIND = re.compile(r"^.*?(?:[:\uff1a]|\s-\s)\s*")
#: The service answers any of these with an error.
_NOT_ASKED = re.compile(r"[^\w\s'&.,-]")
#: What people add to a town, or a listing to a name.
_COUNTRY = re.compile(r"香港(?![仔島])|\bhong\s*kong\b(?!\s*island)|\bhk\b", re.IGNORECASE)
_REGION = re.compile(
    r"新界|九龍(?![城塘灣仔])|\bnew territories\b|\bkowloon\b(?!\s*(?:city|tong|bay))",
    re.IGNORECASE)
#: "Tai Po Road" runs through other towns.
_NO_ROAD = r"(?!\s*(?:道|路|街|徑|公路|road\b|rd\b|street\b|st\b|highway\b|path\b))"


class HKGovPlaceSearch:
    def __init__(self, *, url: str, timeout_seconds: float) -> None:
        self._url, self._timeout = url, aiohttp.ClientTimeout(total=timeout_seconds)

    async def __call__(self, name: str, town: str) -> tuple[float, float] | None:
        """The one place of that name in that town; None for none or several, and without a town.
        Raises OSError when nothing answers."""
        town = _REGION.sub(" ", _COUNTRY.sub(" ", town))
        if not _key(name) or not _key(town):
            return None
        alone = re.sub(rf"[\W_]*{_town(town).pattern}[\W_]*$", "", name, flags=re.IGNORECASE)
        names = {_key(name), _key(alone) or _key(name)}
        # The search reads "Cedar BBQ" as two words and does not find "CEDARBBQ" by them.
        said, there = (" ".join(_NOT_ASKED.sub(" ", one).split()) for one in (alone or name, town))
        for called in dict.fromkeys((said, "".join(said.split()))):
            if (point := _one_place(
                    await self._found(f"{called} {there}"), names, town)) is not None:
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


def _one_place(found: Any, called: set[str], town: str) -> tuple[float, float] | None:
    there = _town(town)
    fits, exact = [], []
    for row in found if isinstance(found, list) else ():
        listed = [str(row.get(field) or "") for field in ("nameZH", "nameEN")]
        if not any(called & _names(one) for one in listed) or not any(
                there.search(str(row.get(field) or "")) for field in (
                    "districtZH", "districtEN", "addressZH", "addressEN")):
            continue
        at = float(row["x"]), float(row["y"])
        fits.append(at)
        if called & {_key(one) for name in listed for one in (name, _COUNTRY.sub(" ", name))}:
            exact.append(at)
    fits = exact or fits
    if not fits or any(math.dist(fits[0], at) > SAME_PLACE_METRES for at in fits):
        return None
    return from_grid(*fits[0])


def _names(listed: str) -> set[str]:
    """What a listing calls the place: its whole name, or the Chinese or the Latin half of it."""
    bare = _KIND.sub("", listed)
    said = {_key(listed), _key(bare), _key(_COUNTRY.sub(" ", bare))}
    halves = {"".join(c for c in one if c.isascii() is latin)
              for one in said for latin in (True, False)
              if re.search(r"[a-z]", one) and re.search(r"[^\W\d_a-z]", one)}
    return (said | {half for half in halves if not half.isdigit()}) - {""}


def _town(said: str) -> re.Pattern[str]:
    """The town as one phrase, "Shatin" as "Sha Tin", and never inside "Tsim Sha Tsui"."""
    phrase = r"[\W_]*".join(map(re.escape, _key(said)))
    return re.compile(rf"(?<![a-z]){phrase}(?![a-z]){_NO_ROAD}", re.IGNORECASE)


def _key(said: object) -> str:
    return "".join(c for c in str(said or "").casefold() if c.isalnum())
