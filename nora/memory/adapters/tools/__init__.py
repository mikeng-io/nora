from __future__ import annotations

from nora.agent.toolkit.spec import _spec


def build(deps):
    from nora.memory.adapters.tools.standing import _make_rollup_read

    rollup_read = _make_rollup_read(deps)
    from nora.memory.adapters.tools.search import _make_graph_search

    graph_search = _make_graph_search(deps)
    from nora.memory.adapters.tools.search import _make_graph_read

    graph_read = _make_graph_read(deps)
    from nora.memory.adapters.tools.intentions import _make_graph_commit

    graph_commit = _make_graph_commit(deps)
    from nora.memory.adapters.tools.profile import _make_graph_dispute

    graph_dispute = _make_graph_dispute(deps)
    from nora.memory.adapters.tools.meta import _make_version_list

    version_list = _make_version_list(deps)
    from nora.memory.adapters.tools.meta import _make_version_read

    version_read = _make_version_read(deps)
    from nora.memory.adapters.tools.meta import _make_checkpoint_update

    checkpoint_update = _make_checkpoint_update(deps)
    return (
        _spec("rollup_read", rollup_read),
        _spec("graph_search", graph_search),
        _spec("graph_read", graph_read),
        _spec("graph_commit", graph_commit),
        _spec("graph_dispute", graph_dispute),
        _spec("version_list", version_list),
        _spec("version_read", version_read),
        _spec("checkpoint_update", checkpoint_update),
    )
