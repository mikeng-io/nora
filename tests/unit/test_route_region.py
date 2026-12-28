"""Google place search and routes are biased toward a region and language only when `[route]`
names them: core assumes no region, and an operator's `region_code`/`language_code` reach both
requests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.config import RouteConfig
from nora.location import wire

_PLACE = {"id": "p", "displayName": {"text": "Generated Hall"},
          "location": {"latitude": 1.0, "longitude": 2.0}}


@pytest.fixture
async def google():
    bodies: dict[str, dict] = {}

    async def places(request: web.Request) -> web.Response:
        bodies["places"] = await request.json()
        return web.json_response({"places": [_PLACE]})

    async def routes(request: web.Request) -> web.Response:
        bodies["routes"] = await request.json()
        return web.json_response({})

    app = web.Application()
    app.router.add_post("/v1/places:searchText", places)
    app.router.add_post("/directions/v2:computeRoutes", routes)
    server = TestServer(app)
    await server.start_server()
    base = str(server.make_url("/")).rstrip("/")
    yield base, bodies
    await server.close()


@pytest.mark.parametrize("configured,expected", [
    ({}, {}),
    ({"region_code": "GB", "language_code": "en-GB"},
     {"regionCode": "GB", "languageCode": "en-GB"}),
])
async def test_route_requests_carry_only_the_configured_bias(google, configured, expected):
    base, bodies = google
    cfg = SimpleNamespace(
        route=RouteConfig(enabled=True, routes_url=f"{base}/directions/v2:computeRoutes",
                          places_url=f"{base}/v1/places:searchText", **configured),
        key_for=lambda _service, at_host: at_host,
        credentials={"GOOGLE_MAPS_API_KEY": "generated-key"},
    )
    await wire.route(cfg).route_client.route("Generated Hall", "Generated Hall")
    for request in ("places", "routes"):
        bias = {k: v for k, v in bodies[request].items() if k in ("regionCode", "languageCode")}
        assert bias == expected, request
