"""Generated SQL/directory and real route HTTP adapters verify selected saved names."""

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.managed import PersonLifecycle
from nora.domain.presence import SavedPlace
from nora.infra.routes import RouteClient
from nora.infra.routes.places import PlaceResolver
from nora.location.adapters.tools import build
from tests.integration.test_managed_presence import CIRCLE, PERSON
from tests.integration.test_managed_presence import case as case
from tests.integration.test_managed_presence import location as location

HOME = "Generated Saved Home"
DEST = "Generated Public Station"


def _point(step):
    return tuple(round(value + step / 100, 5) for value in (22.3, 114.1))


def _waypoint(step):
    lat, lng = _point(step)
    return {"latitude": lat, "longitude": lng}


@pytest.fixture
async def routing(case, location):
    await case.store.replace_places(circle_id=CIRCLE, places=[
        SavedPlace(CIRCLE, "generated-home", HOME, *_point(0), 1),
        SavedPlace(CIRCLE, "generated-unused", "Generated Unused Saved Alias", *_point(1), 1),
    ])
    env = SimpleNamespace(queries=[], requests=[], hold=False, lose_directory=False)
    points = {HOME: _point(21), DEST: _point(11), "Generated Public Park": _point(12)}

    async def places(request):
        assert request.headers["X-Goog-Api-Key"] == "generated-test-key"
        query = (await request.json())["textQuery"]
        env.queries.append(query)
        if query not in points:
            return web.json_response({"places": []})
        lat, lng = points[query]
        return web.json_response({"places": [{"id": "generated-public-place",
            "displayName": {"text": query}, "formattedAddress": "Generated Public Address",
            "location": {"latitude": lat, "longitude": lng}}]})

    async def routes(request):
        body = await request.json()
        assert body["origin"]["location"]["latLng"]
        assert body["destination"]["location"]["latLng"]
        env.requests.append(body)
        if env.hold:
            await case.bindings.hold_identity(person_id=PERSON, operation_id="generated-route-hold")
        if env.lose_directory:
            case.status = 503
            await case.collector.collect_once(case.circle, now_ms=int(time.time() * 1000))
        return web.json_response({"routes": [{"duration": "120s", "distanceMeters": 500,
                                               "legs": [{"steps": []}]}]})

    app = web.Application()
    app.router.add_post("/places", places)
    app.router.add_post("/routes", routes)
    async with TestServer(app) as server:
        source = RouteClient(api_key="generated-test-key",
            routes_url=str(server.make_url("/routes")),
            resolver=PlaceResolver(api_key="generated-test-key",
                search_url=str(server.make_url("/places")), timeout_seconds=60))
        env.deps = replace(
            location.deps,
            collaborators=replace(
                location.deps.collaborators,
                location=replace(location.deps.collaborators.location, route_source=source),
            ),
        )
        env.tools = {tool.name: tool.call for tool in build(env.deps)}
        yield env


def _origin(routing):
    return routing.requests[-1]["origin"]["location"]["latLng"]


async def test_plain_saved_name_uses_private_coordinate_without_public_name_lookup(
    case, location, routing,
):
    listed = await routing.tools["place_list"]()
    assert listed["status"] == "ok" and HOME in listed["names"]
    result = await routing.tools["route_search"]("  " + HOME.upper() + "  ", DEST)
    assert result["status"] == "ok", result
    assert routing.queries == [DEST]
    assert _origin(routing) == _waypoint(0)
    assert "22.3" not in str(result) and "114.1" not in str(result)


@pytest.mark.parametrize("change", ["revoked", "held", "suspended", "directory-outage"])
async def test_later_route_never_reuses_private_coordinate_after_current_authority_changes(
    case, location, routing, change,
):
    assert (await routing.tools["route_search"](HOME, DEST))["status"] == "ok"
    assert _origin(routing) == _waypoint(0)
    if change == "revoked":
        await case.bindings.revoke_binding(account=case.ident)
    elif change == "held":
        await case.bindings.hold_identity(person_id=PERSON, operation_id="generated-route-revoke")
    elif change == "suspended":
        await case.bindings.set_lifecycle(person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
    else:
        case.status = 503
        await case.collector.collect_once(case.circle, now_ms=int(time.time() * 1000))
    routing.queries.clear()
    result = await routing.tools["route_search"](HOME, DEST)
    assert result["status"] == "ok", result
    assert set(routing.queries) == {HOME, DEST}
    assert _origin(routing) == _waypoint(21)


async def test_route_withholds_private_result_after_a_late_hold(case, location, routing):
    routing.hold = True
    result = await routing.tools["route_search"](HOME, DEST)
    assert routing.requests and _origin(routing) == _waypoint(0)
    assert result["status"] == "unavailable" and "duration_seconds" not in result
    await case.bindings.release_identity_hold(person_id=PERSON, operation_id="generated-route-hold")
    routing.hold = False
    assert (await routing.tools["route_search"](HOME, DEST))["status"] == "ok"


async def test_public_route_does_not_retain_an_unrelated_private_circle_dependency(
    case, location, routing,
):
    routing.lose_directory = True
    result = await routing.tools["route_search"]("Generated Public Park", DEST)
    assert result["status"] == "ok", result
    assert _origin(routing) == _waypoint(12)
    assert set(routing.queries) == {"Generated Public Park", DEST}
    assert (await routing.tools["place_list"]())["status"] == "unavailable"
    case.status = 200
    await case.collector.collect_once(case.circle, now_ms=int(time.time() * 1000))
    routing.lose_directory = False
    assert (await routing.tools["route_search"](HOME, DEST))["status"] == "ok"
    assert _origin(routing) == _waypoint(0)


@pytest.mark.parametrize(("switched_on", "step"), [(False, 21), (True, 0)], ids=["off", "on"])
async def test_untrusted_room_with_outsider_never_receives_saved_coordinates(
    case, location, routing, switched_on, step,
):
    """The room's switch decides, and an unknown account in it changes nothing."""
    from nora.agent.room import Room
    from nora.testing import FakeRosterSource

    room = Room(platform="signal", conversation_id="generated-location-room",
        access=location.access,
        roster_source=FakeRosterSource(groups={"generated-location-room": (
            frozenset({"+85290000140"}), frozenset({"generated-unmapped-sender"}))}))
    lineage = routing.deps.lineage
    rooms = tuple(replace(facts, location=switched_on) for facts in lineage.rooms)
    lineage = replace(lineage, rooms=rooms, _by_id={
        (facts.platform, facts.primary_id): facts for facts in rooms})
    tools = {tool.name: tool.call for tool in build(
        replace(
            routing.deps,
            turn=replace(routing.deps.turn, room=room, location_trusted=switched_on),
            collaborators=replace(
                routing.deps.collaborators,
                memory=replace(routing.deps.collaborators.memory, lineage=lineage),
            ),
        ))}
    result = await tools["route_search"](HOME, DEST)
    assert result["status"] == "ok", result
    assert _origin(routing) == _waypoint(step)
    assert (await routing.tools["route_search"](HOME, DEST))["status"] == "ok"
    assert _origin(routing) == _waypoint(0)


@pytest.mark.parametrize("fault", ["access", "circles"])
async def test_an_outage_is_told_as_one_and_never_as_location_being_off(
    case, location, routing, monkeypatch, fault,
):
    """The circles are read twice: by the tool, and for who may hear. Here only the second fails.
    A saved place is the unit's, so it needs no circle."""
    accounts = location.access._presence_accounts
    if fault == "access":
        monkeypatch.setattr(location.services.authority._grants, "down", True)
    else:
        async def failed():
            raise RuntimeError("generated outage")

        monkeypatch.setattr(accounts, "current_circles", failed)
    for tool, asked in (("location_read", {"person": "Generated"}),
                        ("location_query", {"what": "day"}), ("place_list", {})):
        told = await routing.tools[tool](**asked)
        needed = fault == "access" or tool != "place_list"
        assert told["status"] == ("unavailable" if needed else "ok"), (tool, told)
        assert "location is off" not in told["note"]


async def test_an_installation_without_circles_has_none_and_no_outage(case, location, monkeypatch):
    accounts = location.access._presence_accounts
    scope = location.room_scope
    assert (await location.access.lineage_snapshot((scope,))).circles_unread is False
    monkeypatch.setattr(accounts, "_observations", None)
    snapshot = await location.access.lineage_snapshot((scope,))
    assert snapshot.circles == () and snapshot.circles_unread is False
