"""The core `ReverseGeocoder` contract (tests/contract/test_geocoder_contract.py), run over
`HKGovGeocoder`: the contract's tests are imported here and its two fixtures overridden, so the
plugin's backend passes the very suite Google's does."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from nora_hk.geocode import HKGovGeocoder

from nora.domain.ports import ReverseGeocoder
from tests.contract.test_geocoder_contract import (  # noqa: F401 — collected here, over hkgov
    _keep,
    test_a_coordinate_answers_a_place_name,
    test_a_coordinate_resolves_to_both_languages_joined,
    test_a_failure_is_none_and_never_raises,
    test_a_stationary_coordinate_is_fetched_once_then_cached,
    test_the_areas_kept_are_what_the_screen_keeps_and_none_without_one,
    test_the_areas_of_a_coordinate_are_stored_beside_its_address,
)


class _HKGovAdapter:
    """`HKGovGeocoder` against a fake Esri reverseGeocode host (langCode=zh|en)."""

    async def start(self) -> None:
        self.requests: list[str] = []
        self._ok = True

        async def handler(request: web.Request) -> web.Response:
            self.requests.append(request.query.get("langCode", ""))
            if not self._ok:
                # ArcGIS reports failure as a 200 with an error object.
                return web.json_response({"error": {"code": 400, "message": "nope"}})
            zh = request.query.get("langCode") == "zh"
            return web.json_response({"address": {
                "LongLabel": "元朗形點" if zh else "Yoho Mall",
                "Neighborhood": "元朗" if zh else "Yuen Long",
                "City": "新界" if zh else "New Territories",
            }, "location": {}})

        app = web.Application()
        app.router.add_get("/rev", handler)
        self._server = TestServer(app)
        await self._server.start_server()
        url = str(self._server.make_url("/rev"))
        self.geocoder = HKGovGeocoder(service_url=url, token="t")  # noqa: S106
        self.with_store = lambda store, screen=_keep: HKGovGeocoder(
            service_url=url, token="t", cache_store=store, area_screen=screen,  # noqa: S106
        )

    async def stop(self) -> None:
        await self._server.close()

    def break_it(self) -> None:
        self._ok = False


@pytest.fixture
async def adapter():
    a = _HKGovAdapter()
    await a.start()
    yield a
    await a.stop()


@pytest.fixture
async def geocoder(adapter):
    return adapter


def test_hkgov_geocoder_satisfies_the_port() -> None:
    assert isinstance(HKGovGeocoder(service_url="http://x/rev", token="t"),  # noqa: S106
                      ReverseGeocoder)
