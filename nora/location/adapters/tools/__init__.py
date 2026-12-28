from __future__ import annotations

from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any

from nora.agent.toolkit.spec import _spec
from nora.location.adapters.tools.own_chat import in_own_chat
from nora.location.app.circles import ScopedCircles


def _scope(deps):
    """The room's scoped circle reader, and the deps whose reads go through it."""
    # A replayed pass reads the record as it was, and the map is only ever as it is now.
    reader = ScopedCircles(
        deps.room, deps.presence_circles, None if deps.historical else deps.map_reads)
    scoped = SimpleNamespace(**{**vars(deps), "metrics": reader.metrics(deps.metrics)},
                             circle_reader=reader, clearance=deps.clearance,
                             read_unit=deps._unit, _now_ms=deps._now_ms)
    return reader, scoped


def scoped(deps, factories: Mapping[str, Callable[[Any], Any]]):
    """Build each named tool over the room's scoped circle reader and guard it like this area's
    own, in the order given."""
    reader, scoped_deps = _scope(deps)
    built = [(name, make(scoped_deps)) for name, make in factories.items()]
    return tuple(_spec(name, reader.guarded(call, name, deps.metrics)) for name, call in built)


def build(deps):
    metrics = deps.metrics
    reader, deps = _scope(deps)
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
    told = in_own_chat(deps, reader, {
        "location_read": location_read, "location_query": location_query,
        "routine_read": routine_read})
    route_search = reader.guarded(route_search, "route_search", metrics)
    place_read = reader.guarded(place_read, "place_read", metrics)
    place_list = reader.guarded(place_list, "place_list", metrics)
    location_read = reader.guarded(told["location_read"], "location_read", metrics)
    location_query = reader.guarded(told["location_query"], "location_query", metrics)
    routine_read = reader.guarded(told["routine_read"], "routine_read", metrics)
    return (
        _spec("route_search", route_search),
        _spec("place_read", place_read),
        _spec("place_list", place_list),
        _spec("location_read", location_read),
        _spec("location_query", location_query),
        _spec("routine_read", routine_read),
    )
