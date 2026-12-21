"""The offline evaluation registry carries the plugin's tools over its canned sources exactly where
the plugin runs, so its routing cases meet tools that answer instead of absent ones."""

from __future__ import annotations

import pytest

from nora.agent.room import Room
from nora.obs.metrics import Metrics
from tests.offline_eval_support import build_eval_tool_registry

_CALLS = {
    "transit_read": {"route": "K73"},
    "weather_read": {"place": "Hong Kong"},
    "parking_read": {"name": "Generated Car Park"},
    "parking_search": {"place": "Generated Plaza"},
}


def _specs(plugins):
    registry = build_eval_tool_registry(plugins=plugins)
    specs = registry.specs(
        store=None, conversation_id="generated", conversation_type="group", persons=None,
        deliverer=None, metrics=Metrics(),
        room=Room(platform="signal", conversation_id="generated", roster_source=None,
                  persons=None))
    return {spec.name: spec for spec in specs}


@pytest.mark.parametrize("plugins", [("hk",), None], ids=["enabled", "installed_no_config"])
async def test_the_canned_eval_registry_offers_the_plugins_tools_answering_ok(plugins):
    specs = _specs(plugins)
    for name, arguments in _CALLS.items():
        result = await specs[name].call(**arguments)
        assert result["status"] == "ok", (name, result)


def test_a_config_enabling_no_plugin_offers_none_of_its_tools():
    assert not set(_CALLS) & set(_specs(()))
