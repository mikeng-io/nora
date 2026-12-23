"""Location reads, wayfinding and the map read: positions and past days."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.location import wire as wire
    from nora.location.adapters.api import (
        Coordinate as Coordinate,
    )
    from nora.location.adapters.api import (
        PositionItem as PositionItem,
    )
    from nora.location.adapters.api import (
        PositionReading as PositionReading,
    )
    from nora.location.adapters.api import (
        positions_route as positions_route,
    )
    from nora.location.adapters.days_api import DaySources as DaySources
    from nora.location.adapters.days_api import map_routes as map_routes

_API_EXPORTS = frozenset({"Coordinate", "PositionItem", "PositionReading", "positions_route"})
_DAY_EXPORTS = frozenset({"DaySources", "map_routes"})


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    if name in _DAY_EXPORTS:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.adapters.days_api"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
