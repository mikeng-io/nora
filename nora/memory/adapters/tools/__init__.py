from __future__ import annotations

from nora.agent.toolkit.spec import _spec


def build(deps):
    from nora.memory.adapters.tools.search import graph_read_specs

    reads = graph_read_specs(deps)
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
    from nora.memory.adapters.tools.offers import _make_offer_create

    offer_create = _make_offer_create(deps)
    return (
        reads["graph_search"],
        reads["graph_read"],
        _spec("graph_commit", graph_commit),
        _spec("graph_dispute", graph_dispute),
        _spec("offer_create", offer_create),
        _spec("version_list", version_list),
        _spec("version_read", version_read),
        _spec("checkpoint_update", checkpoint_update),
    )
