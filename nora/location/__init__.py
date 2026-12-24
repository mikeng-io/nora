"""Location reads, wayfinding, the map read, positions and past days, and saved places."""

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
    from nora.location.adapters.places_api import (
        place_operations_route as place_operations_route,
    )
    from nora.location.adapters.places_api import (
        places_route as places_route,
    )
    from nora.location.app.place_ids import PlaceIds as PlaceIds
    from nora.location.app.place_ids import told_place_ids as told_place_ids
    from nora.location.domain.ride_check import check_guesses as check_guesses
    from nora.location.domain.rides import RailLine as RailLine
    from nora.location.domain.rides import RailStop as RailStop
    from nora.location.wire import DoorPlaces as DoorPlaces

_API_EXPORTS = frozenset({"Coordinate", "PositionItem", "PositionReading", "positions_route"})
_DAY_EXPORTS = frozenset({"DaySources", "map_routes"})
_PLACES_EXPORTS = frozenset({"place_operations_route", "places_route"})
_RAIL_EXPORTS = frozenset({"RailLine", "RailStop"})
_PLACE_ID_EXPORTS = frozenset({"PlaceIds", "told_place_ids"})


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name == "DoorPlaces":
        import importlib

        return importlib.import_module(f"{__name__}.wire").DoorPlaces
    if name == "check_guesses":
        import importlib

        return importlib.import_module(f"{__name__}.domain.ride_check").check_guesses
    if name in _PLACE_ID_EXPORTS:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.app.place_ids"), name)
    if name in _RAIL_EXPORTS:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.domain.rides"), name)
    if name in _PLACES_EXPORTS:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.adapters.places_api"), name)
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    if name in _DAY_EXPORTS:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.adapters.days_api"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
