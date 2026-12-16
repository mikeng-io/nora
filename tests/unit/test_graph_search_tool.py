"""Tool discovery and argument schema for the Cognitive Graph read service."""

from nora.agent.registry import ToolRegistry


def test_graph_read_takes_a_handle_and_graph_search_takes_scoped_filters():
    params = ToolRegistry().tool_param_names()
    assert params["graph_read"] == {"id", "depth"}
    assert params["graph_search"] == {
        "query", "person", "since", "until", "depth", "kind", "text", "sender", "exact_terms",
    }
