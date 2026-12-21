"""`[presence] geocode_provider = "hkgov"` selects the plugin's adapter for core's geocoder port,
from the settings an operator wrote under `[presence]` before the plugin existed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from nora_hk.geocode import HKGovGeocoder
from nora_hk.plugin import PLUGIN

from nora.app.composition_readers import reverse_geocoder
from nora.config import ConfigError, load
from tests.builders import copy_example_config
from tests.unit.test_eval_full_restore import assert_screens_its_areas

_HOST_PRESENCE = (
    '[presence]\ngeocode_provider = "hkgov"\n'
    'hkgov_geocode_url = "https://example.invalid/reverseGeocode"\n'
    'hkgov_token_env = "GENERATED_MAPS_TOKEN"\n'
)


def _with_host_presence(path: Path) -> Path:
    """The host's config: the geocoder settings under `[presence]`, none under the plugin."""
    text = re.sub(r"(?ms)^\[plugins\.hk\.geocoder\].*?\n\n", "", path.read_text())
    path.write_text(text.replace("[presence]\n", _HOST_PRESENCE, 1))
    return path


@pytest.mark.parametrize("enabled", [False, True])
def test_the_host_presence_settings_compose_the_hkgov_geocoder(
    hk_config_path, monkeypatch, enabled,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    path = _with_host_presence(hk_config_path)
    if enabled:
        path.write_text(path.read_text().replace(
            "[content_checks]\nenabled = false", "[content_checks]\nenabled = true", 1))
    cfg = load(path)
    geo = reverse_geocoder(cfg, {"GENERATED_MAPS_TOKEN": "a-token"}, cache_store=None)
    assert isinstance(geo, HKGovGeocoder)
    assert geo._service_url == "https://example.invalid/reverseGeocode"
    assert_screens_its_areas(geo, enabled)
    assert reverse_geocoder(cfg, {}, cache_store=None) is None  # no token, no geocoder


def test_hkgov_without_the_plugin_enabled_stops_the_config(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    path = copy_example_config(tmp_path)
    path.write_text(path.read_text().replace(
        "[presence]\n", '[presence]\ngeocode_provider = "hkgov"\n', 1))
    with pytest.raises(ConfigError, match="geocode_provider 'hkgov' is not available"):
        load(path)


def test_the_geocoder_token_is_scrubbed_from_logs():
    settings = PLUGIN.settings.model_validate({"geocoder": {"token_env": "GENERATED_TOKEN"}})
    assert tuple(PLUGIN.credential_envs(settings)) == ("GENERATED_TOKEN",)
