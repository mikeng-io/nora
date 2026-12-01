"""Template endpoints keep their historical values and reach the deployed clients."""

import ast
from pathlib import Path

import pytest

from nora.infra.external_files.google_drive import DRIVE_URL, SHEETS_URL
from nora.infra.geocode import GEOCODE_URL
from nora.infra.giphy import GIPHY_URL
from nora.infra.google.auth import TOKEN_URL
from nora.infra.image_gen.openai_api_adapter import OPENAI_API_BASE_URL
from nora.infra.image_gen.openai_codex_adapter import CODEX_BASE_URL
from nora.infra.image_gen.openai_codex_oauth import OPENAI_AUTH_ISSUER
from nora.infra.image_gen.xai_adapter import XAI_API_BASE
from nora.infra.image_gen.xai_oauth import XAI_OAUTH_ISSUER
from nora.infra.parking.client import INDEX_URL
from nora.infra.parking.street import OCCUPANCY_URL, SPACES_URL
from nora.infra.releases import REPOSITORY
from nora.infra.routes.client import ROUTES_URL
from nora.infra.routes.places import PLACES_SEARCH_URL
from nora.infra.steam import STEAM_SUMMARIES_URL
from nora.infra.transit.client import KMB_BASE_URL, MTR_ROUTES_URL, MTR_SCHEDULE_URL, MTR_STOPS_URL

ROOT = Path(__file__).resolve().parents[2]
AGENT = "nora/app/composition_agent.py"
READERS = "nora/app/composition_readers.py"
MEDIA = "nora/app/composition_media.py"


@pytest.mark.parametrize("path,original,module,callee,argument,expression", [
    ("transit.kmb_base_url", KMB_BASE_URL, AGENT, "TransitClient", "kmb_base_url",
     "cfg.transit.kmb_base_url"),
    ("transit.mtr_routes_url", MTR_ROUTES_URL, AGENT, "TransitClient", "mtr_routes_url",
     "cfg.transit.mtr_routes_url"),
    ("transit.mtr_stops_url", MTR_STOPS_URL, AGENT, "TransitClient", "mtr_stops_url",
     "cfg.transit.mtr_stops_url"),
    ("transit.mtr_schedule_url", MTR_SCHEDULE_URL, AGENT, "TransitClient", "mtr_schedule_url",
     "cfg.transit.mtr_schedule_url"),
    ("tool_origins.parking_index_url", INDEX_URL, AGENT, "ParkingClient", "index_url",
     "cfg.tool_origins.parking_index_url"),
    ("street_parking.spaces_url", SPACES_URL, AGENT, "StreetParkingClient", "spaces_url",
     "cfg.street_parking.spaces_url"),
    ("street_parking.occupancy_url", OCCUPANCY_URL, AGENT, "StreetParkingClient", "occupancy_url",
     "cfg.street_parking.occupancy_url"),
    ("route.routes_url", ROUTES_URL, "nora/location/wire.py", "RouteClient", "routes_url",
     "cfg.route.routes_url"),
    ("route.places_url", PLACES_SEARCH_URL, "nora/location/wire.py", "RouteClient", "places_url",
     "cfg.route.places_url"),
    ("presence.google_geocode_url", GEOCODE_URL, READERS, "GoogleGeocoder", "url",
     "cfg.presence.google_geocode_url"),
    ("online.base_url", STEAM_SUMMARIES_URL.split("/ISteamUser")[0], "nora/people/wire.py",
     "SteamPresenceClient", "base_url", "cfg.online.base_url"),
    ("tool_origins.releases_url", REPOSITORY, AGENT, "GithubReleases", "base_url",
     "cfg.tool_origins.releases_url"),
    ("tool_origins.giphy_url", GIPHY_URL, "nora/conversation/wire.py", "GiphyClient", "base_url",
     "cfg.tool_origins.giphy_url"),
    ("image_gen.openai.base_url", OPENAI_API_BASE_URL, MEDIA, "build_image_generator", "base_url",
     "api_cfg.base_url"),
    ("image_gen.openai_codex.base_url", CODEX_BASE_URL, MEDIA, "build_image_generator", "base_url",
     "codex_cfg.base_url"),
    ("image_gen.openai_codex.issuer_url", OPENAI_AUTH_ISSUER, MEDIA, "OpenAICodexOAuth", "issuer",
     "codex_cfg.issuer_url"),
    ("image_gen.xai.base_url", XAI_API_BASE, MEDIA, "build_image_generator", "base_url",
     "xai_cfg.base_url"),
    ("image_gen.xai.issuer_url", XAI_OAUTH_ISSUER, MEDIA, "XaiOAuth", "issuer",
     "xai_cfg.issuer_url"),
    ("google.token_url", TOKEN_URL, READERS, "GoogleCredentials", "token_url",
     "cfg.google.token_url"),
    ("external_files.drive_url", DRIVE_URL, READERS, "GoogleDriveSource", "drive_url",
     "cfg.external_files.drive_url"),
    ("external_files.sheets_url", SHEETS_URL, READERS, "GoogleDriveSource", "sheets_url",
     "cfg.external_files.sheets_url"),
])
def test_each_template_origin_reaches_its_constructor(
    example_config, path, original, module, callee, argument, expression,
):
    value = example_config
    for part in path.split("."):
        value = getattr(value, part)
    assert value == original
    tree = ast.parse((ROOT / module).read_text())
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == callee
    ]
    assert any(keyword.arg == argument and ast.unparse(keyword.value) == expression
               for call in calls for keyword in call.keywords)


@pytest.mark.parametrize("client,origins", [
    ("ParkingClient", {"index_url"}),
    ("TransitClient", {"kmb_base_url", "mtr_schedule_url", "mtr_routes_url", "mtr_stops_url"}),
    ("StreetParkingClient", {"spaces_url", "occupancy_url"}),
], ids=["parking", "transit", "street-parking"])
def test_registry_clients_never_fall_back_to_default_origins(client, origins):
    violations = []
    for path in sorted((ROOT / "nora").rglob("*.py")):
        source = path.read_text()
        if client not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
                node.func, "id", None,
            )
            if name == client:
                missing = origins - {keyword.arg for keyword in node.keywords}
                if missing:
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}: {sorted(missing)}")
    assert not violations
