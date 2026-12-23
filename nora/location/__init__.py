"""Location reads, wayfinding and the `presence` `positions` map read."""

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
    from nora.location.adapters.api import (
        saved_place_ids as saved_place_ids,
    )
    from nora.location.app.place_ids import PlaceIds as PlaceIds

_API_EXPORTS = frozenset({
    "Coordinate", "PlaceIds", "PositionItem", "PositionReading", "positions_route",
    "saved_place_ids",
})


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
