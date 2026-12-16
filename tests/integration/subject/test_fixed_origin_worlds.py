"""Generated responses at the HTTP boundary used by the production wire functions."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

import jwt
import pytest
from aiohttp import web

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.app.composition_agent import _lookup_tool_args
from nora.app.composition_media import _image_gen_wiring
from nora.app.composition_readers import external_files_source, google_credentials, reverse_geocoder
from nora.conversation.wire import reactions
from nora.domain.external_files import ExternalFileError, ExternalFileRef
from nora.infra.external_files.google_drive import DRIVE_SCOPE
from nora.location.wire import route
from nora.obs.metrics import Metrics
from nora.people.wire import steam
from nora.subject.case_world import CaseWorld
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices
from nora.subject.obtain import _with

_CREDENTIAL = "generated-credential"
_FILE = ExternalFileRef("google_drive", "generated-file", "")
_METRIC_NAMES = (
    "GIPHY_API_KEY", "GOOGLE_MAPS_API_KEY", "STEAM_WEB_API_KEY", "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_OAUTH_REFRESH_TOKEN", "OPENAI_IMAGE_API_KEY",
    "OPENAI_CODEX_REFRESH_TOKEN", "XAI_OAUTH_REFRESH_TOKEN",
)


@dataclass(frozen=True)
class Reply:
    binding: str
    method: str
    path: str
    body: dict | list | str
    status: int = 200


def _lookup(cfg):
    return _lookup_tool_args(cfg, **dict.fromkeys((
        "fetch_client", "giphy_client", "music_bridge", "reaction_picker", "refresher",
        "relay", "route_client", "search_client", "social_client", "version_manifest",
        "vision_client",
    )))


def _model_apps(cfg):
    model = web.Application()
    return {"llm.base_url": model, **dict.fromkeys(
        (f"providers.{name}.base_url" for name in cfg.providers), model)}


async def _transit(cfg, _tmp_path):
    await _lookup(cfg)["transit"].arrivals("K1", near="Generated stop")


async def _street(cfg, _tmp_path):
    await _lookup(cfg)["street_parking"].near(lat=0.125, lng=0.25)


async def _route(cfg, _tmp_path):
    client = route(cfg).route_client
    await client.place_read("Generated museum")
    await client.route("Generated museum", "Generated park", mode="WALK")


async def _geocode(cfg, _tmp_path):
    await reverse_geocoder(cfg, cfg.credentials, None).address_for(lat=0.125, lng=0.25)


async def _steam(cfg, _tmp_path):
    await steam(cfg).steam_client.summaries(steam_ids=frozenset({"generated-player"}))


async def _release(cfg, _tmp_path):
    await _lookup(cfg)["releases"].list()


async def _giphy(cfg, _tmp_path):
    await reactions(cfg, None, None, None).giphy_client.search(query="generated wave")


async def _image(cfg, tmp_path):
    generator, _ = _image_gen_wiring(cfg, Metrics(), cfg.credentials, state_dir=tmp_path)
    assert generator is not None
    return await generator.generate(prompt="A generated pond")


async def _drive(cfg, _tmp_path):
    client = external_files_source(cfg, google_credentials(cfg, metrics=Metrics()))
    assert client is not None
    with suppress(ExternalFileError):
        await client.read(ref=_FILE, part=1)


_PLACES = {"places": [{"id": "generated-place", "displayName": {"text": "Generated"},
                       "location": {"latitude": 0.125, "longitude": 0.25}}]}
_CODEX_TOKEN = jwt.encode({
    "exp": 4_000_000_000,
    "https://api.openai.com/auth": {"chatgpt_account_id": "generated-account"},
}, key="", algorithm="none")


@pytest.mark.parametrize("probe,overrides,replies", [
    pytest.param(_transit, {}, [
        Reply("transit.kmb_base_url", "GET", "/v1/transport/kmb/route/", {"data": []}),
        Reply("transit.kmb_base_url", "GET", "/v1/transport/kmb/stop", {"data": []}),
        Reply("transit.mtr_routes_url", "GET", "/data/mtr_bus_routes.csv",
              "ROUTE_ID,ROUTE_NAME_ENG,LINE_UP\nK1,Generated to Park,K1_P\n"),
        Reply("transit.mtr_stops_url", "GET", "/data/mtr_bus_stops.csv", ""),
        Reply("transit.mtr_schedule_url", "POST", "/v1/transport/mtr/bus/getSchedule", {}),
    ], id="transit"),
    pytest.param(_street, {}, [
        Reply("street_parking.spaces_url", "GET",
              "/td/psiparkingspaces/spaceinfo/parkingspaces.csv", "generated"),
        Reply("street_parking.occupancy_url", "GET",
              "/td/psiparkingspaces/occupancystatus/occupancystatus.csv", "generated"),
    ], id="street-parking"),
    pytest.param(_route, {"route.enabled": True}, [
        Reply("route.places_url", "POST", "/v1/places:searchText", _PLACES),
        Reply("route.routes_url", "POST", "/directions/v2:computeRoutes", {"routes": []}),
    ], id="routes-and-places"),
    pytest.param(_geocode, {}, [
        Reply("presence.google_geocode_url", "GET", "/maps/api/geocode/json",
              {"status": "ZERO_RESULTS"}),
    ], id="geocode"),
    pytest.param(_steam, {"online.enabled": True}, [
        Reply("online.base_url", "GET", "/ISteamUser/GetPlayerSummaries/v2/",
              {"response": {"players": []}}),
    ], id="steam"),
    pytest.param(_release, {}, [
        Reply("tool_origins.releases_url", "GET", "/repos/mikeng-io/nora/releases/latest",
              {"tag_name": "v0.0.0", "draft": False, "prerelease": False,
               "published_at": "2001-01-01T00:00:00Z"}),
    ], id="releases"),
    pytest.param(_giphy, {"reaction.enabled": False}, [
        Reply("tool_origins.giphy_url", "GET", "/v1/gifs/search", {"data": []}),
    ], id="giphy"),
    pytest.param(_image, {"image_gen.enabled": True, "image_gen.provider": "openai"}, [
        Reply("image_gen.openai.base_url", "POST", "/v1/images/generations", {}, 400),
    ], id="openai-image"),
    pytest.param(_image, {"image_gen.enabled": True, "image_gen.provider": "openai_codex"}, [
        Reply("image_gen.openai_codex.issuer_url", "POST", "/oauth/token",
              {"access_token": _CODEX_TOKEN}),
        Reply("image_gen.openai_codex.base_url", "POST", "/backend-api/codex/images/generations",
              {}, 400),
    ], id="codex-image-and-oauth"),
    pytest.param(_drive, {"external_files.enabled": True}, [
        Reply("google.token_url", "POST", "/token",
              {"scope": DRIVE_SCOPE, "access_token": _CREDENTIAL, "expires_in": 3600}),
        Reply("external_files.drive_url", "GET", "/drive/v3/files/generated-file",
              {"mimeType": "application/vnd.google-apps.spreadsheet"}),
        Reply("external_files.sheets_url", "GET", "/v4/spreadsheets/generated-file", {}, 503),
    ], id="drive-sheets-and-oauth"),
])
async def test_each_origin_serves_the_client_and_is_required(
    example_config, monkeypatch, tmp_path, probe: Callable, overrides, replies,
):
    for name in _METRIC_NAMES:
        monkeypatch.setenv(name, _CREDENTIAL)
    cfg = example_config
    for path, value in overrides.items():
        cfg = _with(cfg, path, value)
    paths = {reply.binding for reply in replies}

    async def exercise(missing: str | None) -> None:
        calls = set()
        apps = _model_apps(cfg)
        apps.update({path: web.Application() for path in paths if path != missing})
        for reply in replies:
            if reply.binding not in apps:
                continue

            async def answer(request: web.Request, row: Reply = reply) -> web.Response:
                calls.add((row.binding, request.method, request.path))
                if isinstance(row.body, str):
                    return web.Response(status=row.status, text=row.body)
                return web.json_response(row.body, status=row.status)

            apps[reply.binding].router.add_route(reply.method, reply.path, answer)
        async with IsolatedServices(database_url="sqlite://", applications=apps,
                                    promote_denials=True) as env:
            folder = tmp_path / (missing or "bound")
            folder.mkdir()
            await probe(env.bind_config(cfg), folder)
            if missing is None:
                assert calls == {(reply.binding, reply.method, urlsplit(reply.path).path)
                                 for reply in replies}

    await exercise(None)
    for missing in sorted(paths):
        with pytest.raises(BoundaryEvidenceError, match="external_dependency_not_isolated"):
            await exercise(missing)


@pytest.mark.parametrize("tool,arguments", [
    ("transit_read", {"route": "K1"}),
    ("parking_read", {"name": "Generated Garage"}),
])
async def test_unwired_registry_tools_report_unavailable_without_egress(tool, arguments):
    registry = ToolRegistry(transit=None, parking=None, street_parking=None)
    specs = registry.specs(
        store=None, conversation_id="generated", conversation_type="group",
        persons=None, deliverer=None, metrics=Metrics(),
        room=Room(platform="signal", conversation_id="generated", roster_source=None, persons=None),
    )
    spec = next(spec for spec in specs if spec.name == tool)
    async with IsolatedServices(database_url="sqlite://", applications={}, promote_denials=True):
        result = await spec.call(**arguments)
    assert result["status"] == "unavailable"
    assert "couldn't check" in result["note"]


async def _car_park(cfg, _tmp_path):
    result = await _lookup(cfg)["parking"].vacancy(name="Generated Garage")
    return None if result is None else (result["vacancy"], result["address"])


async def _xai(cfg, tmp_path):
    image = await _image(cfg, tmp_path)
    return image.status, image.raw


_PARKING_INDEX = (
    "Parking ID,Car Park Name (English),Parking Vacancy Data,Basic Information\n"
    "generated,Generated Garage,${service_origin}/vacancy,${service_origin}/basic\n"
)


@pytest.mark.parametrize("probe,overrides,bindings,endpoints,expected", [
    pytest.param(_car_park, {}, {"tool_origins.parking_index_url": "parking"}, {
        "parking": [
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
        ],
    }, (7, "Generated Road"), id="car-park"),
    pytest.param(_xai, {"image_gen.enabled": True, "image_gen.provider": "xai"}, {
        "image_gen.xai.issuer_url": "issuer",
        "image_gen.xai.base_url": "images",
    }, {
        "issuer": [
            {"method": "GET", "path": "/.well-known/openid-configuration",
             "response": {"status": 200, "json": {
                 "token_endpoint": "${service_origin}/generated-token",
             }}},
            {"method": "POST", "path": "/generated-token", "response": {
                "status": 200, "json": {"access_token": "generated-access", "expires_in": 7200},
            }},
        ],
        "images": [
            {"method": "POST", "path": "/v1/images/generations",
             "match": {"prompt": "A generated pond", "response_format": "b64_json"},
             "response": {"status": 200, "json": {"data": [{"b64_json": "Z2VuZXJhdGVk"}]}}},
        ],
    }, ("ok", b"generated"), id="xai"),
])
async def test_fixed_entries_can_follow_world_owned_response_urls(
    example_config, monkeypatch, tmp_path, probe, overrides, bindings, endpoints, expected,
):
    monkeypatch.setenv("XAI_OAUTH_REFRESH_TOKEN", _CREDENTIAL)
    cfg = example_config
    for path, value in overrides.items():
        cfg = _with(cfg, path, value)

    async def exercise(missing: str | None) -> None:
        active = {path: service for path, service in bindings.items() if path != missing}
        playback = CaseWorld({
            "bindings": active, "endpoints": {name: endpoints[name] for name in active.values()},
        }).playback()
        apps = _model_apps(cfg) | playback.applications()
        env = IsolatedServices(database_url="sqlite://", applications=apps, promote_denials=True)
        playback.bind(env)
        async with env:
            folder = tmp_path / (missing or "bound")
            folder.mkdir()
            result = await probe(env.bind_config(cfg), folder)
            if missing is None:
                assert result == expected
                assert {(row["binding"], row["method"], row["path"])
                        for row in playback.request_log} == {
                    (path, row["method"], row["path"])
                    for path, service in bindings.items() for row in endpoints[service]
                }

    await exercise(None)
    for missing in bindings:
        with pytest.raises(BoundaryEvidenceError, match="external_dependency_not_isolated"):
            await exercise(missing)


@pytest.mark.parametrize("bad_body,expected", [
    ({"text": ["generated"]}, "invalid world response text"),
    ({"text": "generated", "json": {}}, "ambiguous world response"),
    ({"text": "generated", "chunks": []}, "ambiguous world response"),
])
def test_world_text_requires_a_string_and_excludes_other_bodies(bad_body, expected):
    with pytest.raises(ValueError, match=expected):
        CaseWorld({
            "bindings": {"tool_origins.parking_index_url": "parking"},
            "endpoints": {"parking": [
                {"method": "GET", "path": "/index", "response": {"status": 200, **bad_body}},
            ]},
        })
