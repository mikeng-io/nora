"""`transit_read` as the plugin declares it: its catalogue entry and its canned eval source."""

from __future__ import annotations


async def test_canned_transit_answers_ok():
    from nora_hk.testing import CannedTransitSource

    assert (await CannedTransitSource().arrivals("K73"))["status"] == "ok"


def test_transit_read_is_declared_live_only_and_not_terminal(hk_config):
    from nora_hk.catalog import TOOLS

    from nora.agent.registry import ToolRegistry
    from nora.app.plugins import plugin_tools
    from tests.builders import HONG_KONG

    assert TOOLS["transit_read"].time_shiftable is False
    assert TOOLS["transit_read"].terminal is False
    registry = ToolRegistry(zone=HONG_KONG, plugins=plugin_tools(hk_config))
    assert "transit_read" not in registry.terminal_tools()
