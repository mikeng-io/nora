"""Context types for graph wake evidence."""

from nora.domain.block_types import BlockType, _t

GRAPH_TYPES: tuple[BlockType, ...] = (
    _t(
        "outcomes_and_corrections",
        "Closure records show how an intention ended and any evidence of its completion. "
        "Messages addressed to you may contain corrections.",
        store="cognitive_graph.outcomes_and_corrections",
        kind="reason to consider this record",
        time="when this change became eligible for review",
    ),
)
