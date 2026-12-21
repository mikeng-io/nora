"""The plugin's settings keep the endpoints they had in core, and each reaches its client: none
falls back to a client default (core's rule:
tests/architecture/test_external_origins_are_wired.py)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from nora_hk.parking.client import INDEX_URL
from nora_hk.parking.street import OCCUPANCY_URL, SPACES_URL
from nora_hk.settings import HkSettings
from nora_hk.transit.client import KMB_BASE_URL, MTR_ROUTES_URL, MTR_SCHEDULE_URL, MTR_STOPS_URL
from nora_hk.weather.hko import HKO_OPENDATA_URL

PACKAGE = Path(__file__).resolve().parents[1] / "nora_hk"
SOURCES = PACKAGE / "sources.py"


@pytest.mark.parametrize("path,original,callee,argument,expression", [
    ("weather.url", HKO_OPENDATA_URL, "HkoWeatherProvider", "url", "settings.weather.url"),
    ("transit.kmb_base_url", KMB_BASE_URL, "TransitClient", "kmb_base_url",
     "settings.transit.kmb_base_url"),
    ("transit.mtr_routes_url", MTR_ROUTES_URL, "TransitClient", "mtr_routes_url",
     "settings.transit.mtr_routes_url"),
    ("transit.mtr_stops_url", MTR_STOPS_URL, "TransitClient", "mtr_stops_url",
     "settings.transit.mtr_stops_url"),
    ("transit.mtr_schedule_url", MTR_SCHEDULE_URL, "TransitClient", "mtr_schedule_url",
     "settings.transit.mtr_schedule_url"),
    ("parking.index_url", INDEX_URL, "ParkingClient", "index_url", "settings.parking.index_url"),
    ("street_parking.spaces_url", SPACES_URL, "StreetParkingClient", "spaces_url",
     "settings.street_parking.spaces_url"),
    ("street_parking.occupancy_url", OCCUPANCY_URL, "StreetParkingClient", "occupancy_url",
     "settings.street_parking.occupancy_url"),
])
def test_each_setting_origin_reaches_its_constructor(path, original, callee, argument, expression):
    value = HkSettings()
    for part in path.split("."):
        value = getattr(value, part)
    assert value == original
    calls = [node for node in ast.walk(ast.parse(SOURCES.read_text()))
             if isinstance(node, ast.Call) and getattr(node.func, "id", None) == callee]
    assert any(keyword.arg == argument and ast.unparse(keyword.value) == expression
               for call in calls for keyword in call.keywords)


@pytest.mark.parametrize("client,origins", [
    ("ParkingClient", {"index_url"}),
    ("StreetParkingClient", {"spaces_url", "occupancy_url"}),
    ("HkoWeatherProvider", {"url"}),
    ("TransitClient", {"kmb_base_url", "mtr_schedule_url", "mtr_routes_url", "mtr_stops_url"}),
], ids=["parking", "street-parking", "weather", "transit"])
def test_clients_never_fall_back_to_default_origins(client, origins):
    violations = []
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
                node.func, "id", None)
            if name == client and origins - {keyword.arg for keyword in node.keywords}:
                violations.append(f"{path.relative_to(PACKAGE)}:{node.lineno}")
    assert not violations
