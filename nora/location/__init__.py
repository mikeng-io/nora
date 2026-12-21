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

_API_EXPORTS = frozenset({"Coordinate", "PositionItem", "PositionReading", "positions_route"})


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
