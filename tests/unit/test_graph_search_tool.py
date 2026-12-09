"""Tool discovery and argument schema for the Cognitive Graph read service."""

from nora.agent.registry import ToolRegistry

_READS = {"graph_search", "graph_read"}




def test_graph_read_arguments_use_graph_ids_and_have_no_kind_filters():
    params = ToolRegistry().tool_param_names()
    assert params["graph_read"] == {"id", "depth"}
    assert params["graph_search"] == {"query", "person", "since", "until", "depth"}
