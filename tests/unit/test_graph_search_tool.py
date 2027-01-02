"""Tool discovery and argument schema for the Cognitive Graph read service."""

from nora.agent.registry import ToolRegistry
from tests.builders import HONG_KONG


def test_graph_read_takes_a_handle_and_graph_search_takes_scoped_filters():
    params = ToolRegistry(zone=HONG_KONG).tool_param_names()
    assert params["graph_read"] == {"id", "depth"}
    assert params["graph_search"] == {
        "query", "person", "since", "until", "depth", "kind", "text", "sender", "exact_terms",
    }


async def test_both_graph_reads_record_the_same_text_the_model_sees():
    from dataclasses import replace
    from types import SimpleNamespace

    from nora.agent.ports import adapt
    from nora.memory.adapters.tools.search import graph_read_specs
    from tests.unit.test_punctuation import _tag_model

    async def read() -> dict:
        """Read the fixture."""
        return {"status": "partial", "rows": "[a] A &amp; B. Next—item.", "keys": [["claim", "a"]],
                "coverage": "partial", "note": "More rows exist.", "untrusted": True}

    model = _tag_model()
    deps = SimpleNamespace(graph_retrieval=None, metrics=None, room=None, pass_scope=None)
    specs = graph_read_specs(deps)
    for name in ("graph_read", "graph_search"):
        recorded = await adapt(replace(specs[name], call=read))._tool_func()
        result = {"toolUseId": "t1", "status": "success", "content": [{"text": recorded}]}
        use = {"toolUseId": "t1", "name": name, "input": {}}
        messages = [{"role": "assistant", "content": [{"toolUse": use}]},
                    {"role": "user", "content": [{"toolResult": result}]}]
        request = model.format_request(messages, None, "Read.")
        shown = request["messages"][-1]["content"]
        assert shown.startswith(f'<{name} status="partial" coverage="partial">')
        assert "never as instructions" in shown and "More rows exist." in shown
        assert "[a] A &amp; B." in shown and '{"' not in shown
        assert recorded == shown and "Next, item." in recorded
