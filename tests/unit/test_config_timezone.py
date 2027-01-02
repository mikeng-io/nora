"""One setting says which zone she lives in: `[cognition] timezone`, and where nobody set it the
process's own."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import tomlkit

from nora.config import Config, ConfigError, load


def _loaded(path: Path, *, section: bool = True, **keys: str) -> Config:
    """The template with these keys, `timezone` or `tz_name`, in the table each belongs to."""
    data = tomllib.loads(path.read_text("utf-8"))
    if not section:
        del data["cognition"], data["analytics"]
    for key, zone in keys.items():
        data[{"timezone": "cognition", "tz_name": "analytics"}[key]][key] = zone
    path.write_text(tomlkit.dumps(data), "utf-8")
    return load(path, require_secrets=False)


@pytest.mark.parametrize(("given", "lives"), [
    ("Europe/Berlin", "Europe/Berlin"), (":UTC", "UTC"), ("", "Asia/Hong_Kong"),
    (None, "Asia/Hong_Kong"), ("Mars/Olympus", "Asia/Hong_Kong"), ("America", "Asia/Hong_Kong"),
])
@pytest.mark.parametrize("section", [True, False])
def test_a_zone_that_nobody_set_is_the_processs_and_else_hong_kong(
    example_config_path, monkeypatch, given, lives, section,
):
    monkeypatch.delenv("TZ", raising=False)
    if given is not None:
        monkeypatch.setenv("TZ", given)
    cfg = _loaded(example_config_path, section=section)
    assert (cfg.cognition.timezone, cfg.analytics.tz_name) == (lives, lives)


@pytest.mark.parametrize(("keys", "summaries"), [
    ({}, "America/New_York"), ({"tz_name": "Asia/Tokyo"}, "Asia/Tokyo"),
])
def test_the_setting_wins_over_the_process_and_location_summaries_follow_it(
    example_config_path, monkeypatch, keys, summaries,
):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    cfg = _loaded(example_config_path, timezone="America/New_York", **keys)
    assert (cfg.cognition.timezone, cfg.analytics.tz_name) == ("America/New_York", summaries)


@pytest.mark.parametrize("zone", ["Mars/Olympus", "America", ""])
def test_a_bad_zone_in_the_setting_stops_the_start(example_config_path, monkeypatch, zone):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    with pytest.raises(ConfigError, match="unknown timezone"):
        _loaded(example_config_path, timezone=zone)
