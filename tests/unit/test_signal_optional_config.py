"""`[platforms.signal]` may be left out; switched on, it says where Signal is."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import tomli_w

from nora.config import Config, ConfigError, load

Edit = Callable[[dict[str, Any]], None]


def _loaded(path: Path, edit: Edit) -> Config:
    data = tomllib.loads(path.read_text())
    edit(data)
    path.write_text(tomli_w.dumps(data))
    return load(path, require_secrets=False)


@pytest.mark.parametrize("leave_out", [
    pytest.param(lambda data: data["platforms"].pop("signal"), id="the-signal-section"),
    pytest.param(lambda data: data.pop("platforms"), id="every-platform-section"),
    pytest.param(lambda data: data["platforms"].update(signal={"enabled": False}),
                 id="all-but-the-switch"),
])
def test_signal_is_off_where_the_settings_leave_it_out(example_config_path, leave_out):
    signal = _loaded(example_config_path, leave_out).platforms.signal

    assert (signal.enabled, signal.base_url, signal.account) == (
        False, "http://signal-bridge:18090", "")


@pytest.mark.parametrize("section, named", [
    ({"enabled": True}, "base_url, account"),
    ({"enabled": True, "account": ""}, "base_url"),
    ({"enabled": True, "base_url": "http://signal-bridge:18090"}, "account"),
    ({"enabled": True, "account": "", "base_url": ""}, "base_url"),
    ({"enabled": True, "account": "", "base_url": "  "}, "base_url"),
])
def test_signal_switched_on_without_what_it_needs_is_refused(example_config_path, section, named):
    with pytest.raises(ConfigError, match=f"enabled = true needs {named}"):
        _loaded(example_config_path, lambda data: data["platforms"].update(signal=section))


def test_signal_switched_on_with_an_unknown_mode_is_refused(example_config_path):
    with pytest.raises(ConfigError, match=r"platforms\.signal\.mode"):
        _loaded(example_config_path,
                lambda data: data["platforms"]["signal"].update(mode="carrier-pigeon"))
