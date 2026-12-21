"""The plugin Nora loads from the `nora.plugins` entry point `hk`."""

from __future__ import annotations

from pathlib import Path

from nora.agent.plugins import Plugin

from .catalog import TOOLS
from .settings import CONFIG_ALIASES, HkSettings
from .sources import build


def _tool_specs(deps, sources):
    from nora.location import wire

    from .tools.parking import _make_parking_read, _make_parking_search
    from .tools.weather import _make_weather_read

    return wire.scoped_tool_specs(deps, {
        "weather_read": lambda d: _make_weather_read(d, sources),
        "parking_read": lambda d: _make_parking_read(d, sources),
        "parking_search": lambda d: _make_parking_search(d, sources),
    })


PLUGIN = Plugin(
    name="hk",
    settings=HkSettings,
    tools=TOOLS,
    tool_specs=_tool_specs,
    sources=build,
    eval_dir=Path(__file__).with_name("evals"),
    config_aliases=CONFIG_ALIASES,
)
