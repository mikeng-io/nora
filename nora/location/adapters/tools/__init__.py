from __future__ import annotations

from types import SimpleNamespace

from nora.agent.toolkit.spec import _spec
from nora.location.app.circles import ScopedCircles


def build(deps):
    reader = ScopedCircles(deps.room, deps.presence_circles)
    metrics = deps.metrics
    deps = SimpleNamespace(**{**vars(deps), "metrics": reader.metrics(metrics)},
                           circle_reader=reader, read_unit=deps._unit, _now_ms=deps._now_ms)
    from nora.location.adapters.tools.routes import _make_transit_read

    transit_read = _make_transit_read(deps)
    from nora.location.adapters.tools.routes import _make_route_search

    route_search = _make_route_search(deps)
    from nora.location.adapters.tools.routes import _make_place_read

    place_read = _make_place_read(deps)
    from nora.location.adapters.tools.routes import _make_place_list

    place_list = _make_place_list(deps)
    from nora.location.adapters.tools.presence import _make_location_read

    location_read = _make_location_read(deps)
    from nora.location.adapters.tools.been import _make_location_query

    location_query = _make_location_query(deps)
    from nora.location.adapters.tools.routine_read import _make_routine_read

    routine_read = _make_routine_read(deps)
    from nora.location.adapters.tools.geo import _make_weather_read

    weather_read = _make_weather_read(deps)
    from nora.location.adapters.tools.geo import _make_parking_read

    parking_read = _make_parking_read(deps)
    from nora.location.adapters.tools.geo import _make_parking_search

    parking_search = _make_parking_search(deps)
    transit_read = reader.guarded(transit_read, "transit_read", metrics)
    route_search = reader.guarded(route_search, "route_search", metrics)
    place_read = reader.guarded(place_read, "place_read", metrics)
    place_list = reader.guarded(place_list, "place_list", metrics)
    location_read = reader.guarded(location_read, "location_read", metrics)
    location_query = reader.guarded(location_query, "location_query", metrics)
    routine_read = reader.guarded(routine_read, "routine_read", metrics)
    weather_read = reader.guarded(weather_read, "weather_read", metrics)
    parking_read = reader.guarded(parking_read, "parking_read", metrics)
    parking_search = reader.guarded(parking_search, "parking_search", metrics)
    return (
        _spec("transit_read", transit_read),
        _spec("route_search", route_search),
        _spec("place_read", place_read),
        _spec("place_list", place_list),
        _spec("location_read", location_read),
        _spec("location_query", location_query),
        _spec("routine_read", routine_read),
        _spec("weather_read", weather_read),
        _spec("parking_read", parking_read),
        _spec("parking_search", parking_search),
    )
