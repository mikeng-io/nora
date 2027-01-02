"""Nora finds a place somebody saved for the unit in that unit's conversations, and it never
stands in for a name of the household's. Driven through her own tools."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    LocationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.agent.whereis import Circle
from nora.domain.presence import SavedPlace
from nora.location.domain.saved_places import UnitPlace
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG, room_lineage
from tests.test_whereis import GRANT, MILES, NORA, STRANGER, _room
from tests.test_whereis import persons as persons
from tests.unit.test_route_bound_place import _Routes

UNIT, OTHER = "family", "work"
_UNSET = object()
NOW = datetime(2026, 12, 23, tzinfo=UTC)
FIRST = Circle("c-1", frozenset({"miles_novak", "grant_carver"}))
SECOND = Circle("c-2", frozenset({"miles_novak", "grant_carver"}))
PUBLIC = "Olympian City"


def _own(name: str, unit: str = UNIT, day: int = 1) -> UnitPlace:
    return UnitPlace(id=f"place:{name}", unit=unit, name=name, lat=1.0, lng=1.0, radius_m=75.0,
                     note=None, saved_by="grant_carver", revision=1,
                     saved_at=datetime(2026, 12, day, tzinfo=UTC))


class _Provider:
    """What the provider holds for each circle; None cannot be read."""

    def __init__(self, held: dict[str, tuple[str, ...]] | None) -> None:
        self.held = held

    async def places_for(self, *, circle_id: str, unit: str | None = None) -> list[SavedPlace]:
        if self.held is None:
            raise RuntimeError("unread")
        return [SavedPlace(circle_id=circle_id, place_id=name, name=name, lat=9.0, lng=9.0,
                           updated_ms=0) for name in self.held.get(circle_id, ())]


def _tools(
    persons: Any,
    own: tuple[UnitPlace, ...] | None = (),
    *,
    provider: dict[str, tuple[str, ...]] | None = None,
    unread: bool = False,
    members: tuple[Any, ...] = (MILES, GRANT, NORA),
    circles: tuple[Circle, ...] = (FIRST, SECOND),
    unit: str | None = UNIT,
    wired: bool = True,
    location: bool = True,
    fail: bool = False,
    lineage: Any = _UNSET,
) -> tuple[Callable[..., Any], Callable[..., Any], _Routes]:
    async def unit_places(asked: str) -> tuple[UnitPlace, ...]:
        if own is None:
            raise RuntimeError("unread")
        return tuple(place for place in own if place.unit == asked)

    routes = _Routes()
    bound_lineage = (
        room_lineage(persons, "g", circles=circles, location=location,
                     people=("miles_novak", "grant_carver"))
        if lineage is _UNSET else lineage
    )
    specs = build_tool_specs(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=None, conversation_id="g", conversation_type="group", persons=persons,
                deliverer=None, metrics=Metrics(), room=_room(persons, members=members, fail=fail),
            ),
            collaborators=ToolCollaborators(
                location=LocationDeps(
                    presence_source=_Provider(None if unread else provider or {}),
                    presence_circles=circles,
                    unit_places=unit_places if wired else None,
                    route_source=routes,
                ),
                memory=MemoryDeps(lineage=bound_lineage),
                runtime=RuntimeDeps(unit_for=lambda _p, _c: unit, clock=lambda: NOW),
            ),
        ),
    )
    by = {spec.name: spec.call for spec in specs}
    return by["route_search"], by["place_list"], routes


@pytest.mark.parametrize("fault", ["the room's list", "a room's people", "who shares"])
async def test_a_saved_name_that_could_not_be_checked_is_told_and_looked_up_nowhere(
    persons: Any, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    """Any other name is looked up as ever, so a room whose list is never told loses nothing."""
    flaw = {"a room's people": "unknown_members", "who shares": "circles_unread"}.get(fault)
    read = LineagePolicy.read_room

    async def flawed(self: Any, **asked: Any) -> Any:
        target = await read(self, **asked)
        # Nobody of the unit is known to be here until the list is read.
        return replace(target, room=replace(target.room, persons=None), **{flaw: True})

    if flaw:
        monkeypatch.setattr(LineagePolicy, "read_room", flawed)
    route, places, routes = _tools(
        persons, (_own("Secret gym"),), provider={"c-1": ("Home",)}, fail=flaw is None,
        location=False)
    told = await places()
    assert told["status"] == "unavailable" and "couldn't check" in told["note"]
    out = await route(origin="secret GYM", destination=PUBLIC)
    assert out["status"] == "unavailable" and routes.calls == []
    assert await _found(route, routes, "Library") is None


async def test_places_are_unread_where_nobody_can_say_who_is_here(persons: Any) -> None:
    _, places, _ = _tools(persons, (_own("Gym"),), circles=(), lineage=None)
    told = await places()
    assert told["status"] == "unavailable" and "couldn't check" in told["note"]


async def _found(route: Callable[..., Any], routes: _Routes, name: str) -> float | None:
    """Where the route starts for `name`, by whose place it is; None goes to the public lookup."""
    assert (await route(origin=name, destination=PUBLIC))["status"] == "ok"
    place = (routes.calls[-1]["local_places"] or {}).get(name.casefold())
    return None if place is None else place.lat


async def test_a_saved_place_is_found_in_its_units_conversations_alone(persons: Any) -> None:
    own = (_own("Climbing hall"),)
    for unit, where in ((UNIT, 1.0), (OTHER, None), (None, None)):
        route, places, routes = _tools(persons, own, unit=unit)
        assert await _found(route, routes, "climbing HALL") == where
        assert (await places()).get("saved_by_people") == (["Climbing hall"] if where else None)


@pytest.mark.parametrize("circle", ["c-1", "c-2"])
async def test_the_households_name_always_wins_in_any_case_and_any_circle(
    persons: Any, circle: str,
) -> None:
    route, places, routes = _tools(
        persons, (_own("home"), _own("Gym")), provider={circle: ("Home",)})
    assert await _found(route, routes, "Home") == 9.0
    assert await _found(route, routes, "gym") == 1.0
    told = await places()
    assert (told["names"], told["saved_by_people"]) == (["Home"], ["Gym"])
    assert "not the household's" in told["note"]


async def test_no_saved_place_fills_a_name_while_the_households_cannot_be_read(
    persons: Any,
) -> None:
    route, places, routes = _tools(persons, (_own("Home"),), unread=True)
    assert (await route(origin="Home", destination=PUBLIC))["status"] == "unavailable"
    assert routes.calls == []  # nor does the saved name go to the public lookup
    assert await _found(route, routes, "Library") is None
    assert (await places())["status"] == "unavailable"


async def test_a_stranger_hears_of_saved_places_only_where_location_is_on(persons: Any) -> None:
    """Without it they are not told that there is one."""
    joined = {"provider": {"c-1": ("Home",)}, "members": (MILES, GRANT, STRANGER, NORA)}
    route, places, routes = _tools(persons, (_own("Gym"),), **joined)
    assert (await _found(route, routes, "Home"), await _found(route, routes, "Gym")) == (9.0, 1.0)
    told = await places()
    assert (told["names"], told["saved_by_people"]) == (["Home"], ["Gym"])
    route, places, routes = _tools(persons, (_own("Gym"),), location=False, **joined)
    assert await _found(route, routes, "Home") is None
    assert await _found(route, routes, "Gym") is None
    told = await places()
    assert told["names"] == [] and "saved_by_people" not in told


async def test_a_unit_that_shares_no_location_still_finds_its_own(persons: Any) -> None:
    route, places, routes = _tools(persons, (_own("Gym"),), circles=())
    assert await _found(route, routes, "Gym") == 1.0
    assert (await places())["saved_by_people"] == ["Gym"]


async def test_what_the_model_reads_is_the_same_while_nobody_saved_a_place(persons: Any) -> None:
    for provider, circles in (({"c-1": ("Home",)}, (FIRST,)), ({}, (FIRST,)), ({}, ())):
        without = _tools(persons, provider=provider, circles=circles, wired=False)
        empty = _tools(persons, (_own("Gym", OTHER),), provider=provider, circles=circles)
        assert await empty[1]() == await without[1]()
        assert await empty[0](origin="Home", destination=PUBLIC) == await without[0](
            origin="Home", destination=PUBLIC)
        assert empty[2].calls == without[2].calls


async def test_a_place_saved_later_than_the_clock_is_not_there_yet(persons: Any) -> None:
    route, _, routes = _tools(persons, (_own("Gym", day=24),))
    assert await _found(route, routes, "Gym") is None


async def test_unread_places_are_not_told_as_none(persons: Any) -> None:
    route, places, routes = _tools(persons, None, provider={"c-1": ("Home",)})
    told = await places()
    assert told["status"] == "unavailable" and "names" not in told
    assert (await route(origin="Gym", destination=PUBLIC))["status"] == "unavailable"
    assert routes.calls == []


async def test_place_read_finds_a_saved_name_itself_and_searches_for_any_other(
    persons: Any,
) -> None:
    class _Public(_Routes):
        async def place_read(self, name: str) -> dict[str, Any]:
            self.calls.append({"name": name})
            return {"status": "not_found"}

    async def of_unit(unit: str) -> tuple[UnitPlace, ...]:
        return (_own("Climbing hall", unit),)

    routes = _Public()
    specs = build_tool_specs(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=None,
                        conversation_id="g",
                        conversation_type="group",
                        persons=persons,
                        deliverer=None,
                        metrics=Metrics(),
                        room=_room(persons, members=(MILES, GRANT, NORA)),
                    ),
                    collaborators=ToolCollaborators(
                        location=LocationDeps(unit_places=of_unit, route_source=routes),
                        memory=MemoryDeps(lineage=room_lineage(persons, "g", circles=(FIRST,))),
                        runtime=RuntimeDeps(unit_for=lambda _p, _c: UNIT, clock=lambda: NOW),
                    ),
                ),
            )
    read = next(spec.call for spec in specs if spec.name == "place_read")
    told = await read(name="climbing HALL")
    assert (told["status"], told["name"], routes.calls) == ("ok", "Climbing hall", [])
    assert "1.0" not in str(told)
    await read(name=PUBLIC)
    assert len(routes.calls) == 1
    unread = build_tool_specs(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=None,
                        conversation_id="g",
                        conversation_type="group",
                        persons=persons,
                        deliverer=None,
                        metrics=Metrics(),
                        room=_room(persons, members=(MILES,), fail=True),
                    ),
                    collaborators=ToolCollaborators(
                        location=LocationDeps(unit_places=of_unit, route_source=routes),
                        memory=MemoryDeps(lineage=room_lineage(persons, "g", circles=(FIRST,))),
                        runtime=RuntimeDeps(unit_for=lambda _p, _c: UNIT, clock=lambda: NOW),
                    ),
                ),
            )
    read = next(spec.call for spec in unread if spec.name == "place_read")
    assert (await read(name="climbing HALL"))["status"] == "unavailable"
    assert len(routes.calls) == 1


async def test_a_doubtful_roster_finds_nothing(persons: Any) -> None:
    route, places, routes = _tools(
        persons, (_own("Gym"),), location=False,
        members=(MILES, frozenset({"+85299999999"}), NORA))
    assert await _found(route, routes, "Gym") is None
    assert "saved_by_people" not in await places()


async def test_the_registry_hands_the_units_places_to_the_tools(persons: Any) -> None:
    async def of_unit(unit: str) -> tuple[UnitPlace, ...]:
        return (_own("Gym", unit),)

    registry = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(
                    location=LocationDeps(unit_places=of_unit),
                    memory=MemoryDeps(lineage=room_lineage(persons, "g", circles=(FIRST,))),
                    runtime=RuntimeDeps(unit_for=lambda _p, _c: UNIT, clock=lambda: NOW),
                ),
            )
    specs = registry.specs(
        store=None, conversation_id="g", conversation_type="group", persons=persons,
        deliverer=None, metrics=Metrics(), room=_room(persons, members=(MILES, GRANT, NORA)))
    told = await next(spec.call for spec in specs if spec.name == "place_list")()
    assert told["saved_by_people"] == ["Gym"]
