"""Context types for graph wake evidence."""

from nora.domain.block_types import BlockType, _t

GRAPH_TYPES: tuple[BlockType, ...] = (
    _t(
        "outcomes_and_corrections",
        "Messages addressed to you may correct an earlier record.",
        store="cognitive_graph.outcomes_and_corrections",
    ),
)
