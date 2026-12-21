"""Each of the plugin's configured origins is the one its client calls, and is required: with
the origin unbound the call is refused at the isolation boundary instead of leaving it. Core's
fixed-origin worlds (tests/integration/subject/test_fixed_origin_worlds.py), over the plugin's
`[plugins.hk]` settings."""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest
from aiohttp import web
from hk_tools import hk_specs
from nora_hk.sources import HkSources

from nora.app.plugins import plugin_tools
from nora.subject.case_world import CaseWorld
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices
from tests.integration.subject.test_fixed_origin_worlds import Reply, _model_apps

_STREET = [
    Reply("plugins.sections.hk.street_parking.spaces_url", "GET",
          "/td/psiparkingspaces/spaceinfo/parkingspaces.csv", "generated"),
    Reply("plugins.sections.hk.street_parking.occupancy_url", "GET",
          "/td/psiparkingspaces/occupancystatus/occupancystatus.csv", "generated"),
]
_PARKING_INDEX = (
    "Parking ID,Car Park Name (English),Parking Vacancy Data,Basic Information\n"
    "generated,Generated Garage,${service_origin}/vacancy,${service_origin}/basic\n"
)


def _sources(cfg):
    ((_plugin, sources),) = plugin_tools(cfg)
    return sources


_TRANSIT = [
    Reply("plugins.sections.hk.transit.kmb_base_url", "GET", "/v1/transport/kmb/route/",
          {"data": []}),
    Reply("plugins.sections.hk.transit.kmb_base_url", "GET", "/v1/transport/kmb/stop",
          {"data": []}),
    Reply("plugins.sections.hk.transit.mtr_routes_url", "GET", "/data/mtr_bus_routes.csv",
          "ROUTE_ID,ROUTE_NAME_ENG,LINE_UP\nK1,Generated to Park,K1_P\n"),
    Reply("plugins.sections.hk.transit.mtr_stops_url", "GET", "/data/mtr_bus_stops.csv", ""),
    Reply("plugins.sections.hk.transit.mtr_schedule_url", "POST",
          "/v1/transport/mtr/bus/getSchedule", {}),
]


async def _street(sources):
    await sources.street_parking.near(lat=0.125, lng=0.25)


async def _transit(sources):
    await sources.transit.arrivals("K1", near="Generated stop")


@pytest.mark.parametrize("probe,replies", [
    pytest.param(_street, _STREET, id="street_parking"),
    pytest.param(_transit, _TRANSIT, id="transit"),
])
async def test_each_origin_serves_the_client_and_is_required(hk_config, probe, replies):
    paths = {reply.binding for reply in replies}

    async def exercise(missing):
        calls = set()
        apps = _model_apps(hk_config)
        apps.update({path: web.Application() for path in paths if path != missing})
        for reply in replies:
            if reply.binding not in apps:
                continue

            async def answer(request, row=reply):
                calls.add((row.binding, request.method, request.path))
                if isinstance(row.body, str):
                    return web.Response(status=row.status, text=row.body)
                return web.json_response(row.body, status=row.status)

            apps[reply.binding].router.add_route(reply.method, reply.path, answer)
        async with IsolatedServices(database_url="sqlite://", applications=apps,
                                    promote_denials=True) as env:
            await probe(_sources(env.bind_config(hk_config)))
            if missing is None:
                assert calls == {(r.binding, r.method, urlsplit(r.path).path) for r in replies}

    await exercise(None)
    for missing in sorted(paths):
        with pytest.raises(BoundaryEvidenceError, match="external_dependency_not_isolated"):
            await exercise(missing)


async def test_transit_read_unwired_reports_unavailable_without_egress():
    spec = hk_specs(HkSources(transit=None))["transit_read"]
    async with IsolatedServices(database_url="sqlite://", applications={}, promote_denials=True):
        result = await spec.call(route="K1")
    assert result["status"] == "unavailable"
    assert "couldn't check" in result["note"]


async def test_the_car_park_index_follows_world_owned_response_urls(hk_config):
    binding = "plugins.sections.hk.parking.index_url"
    endpoints = {"parking": [
        {"method": "GET", "path": "/td/parking-vacancy/dataspec/car_park_list.csv",
         "response": {"status": 200, "headers": {"Content-Type": "text/csv"},
                      "text": _PARKING_INDEX}},
        {"method": "GET", "path": "/vacancy", "response": {"status": 200, "json": {
            "car_park": [{"vehicle_type": [{"service_category": [
                {"category": "HOURLY", "vacancy": 7},
            ]}]}],
        }}},
        {"method": "GET", "path": "/basic", "response": {"status": 200, "json": {
            "car_park": [{"displayAddress_en": "Generated Road"}],
        }}},
    ]}

    async def exercise(bound):
        active = {binding: "parking"} if bound else {}
        playback = CaseWorld({
            "bindings": active, "endpoints": {name: endpoints[name] for name in active.values()},
        }).playback()
        env = IsolatedServices(database_url="sqlite://",
                               applications=_model_apps(hk_config) | playback.applications(),
                               promote_denials=True)
        playback.bind(env)
        async with env:
            sources = _sources(env.bind_config(hk_config))
            result = await sources.parking.vacancy(name="Generated Garage")
        return result

    result = await exercise(True)
    assert (result["vacancy"], result["address"]) == (7, "Generated Road")
    with pytest.raises(BoundaryEvidenceError, match="external_dependency_not_isolated"):
        await exercise(False)
