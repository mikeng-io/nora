"""Context types for graph wake evidence."""

from nora.domain.block_types import BlockType, _t

GRAPH_TYPES: tuple[BlockType, ...] = (
    _t(
        "open_matters",
        "The plans, questions and ongoing matters of this unit that are still open, by name. "
        "Something new about one of them belongs to it: open it with graph_read and revise it. "
        "A partial list leaves some out.",
        store="cognitive_graph.open_matters",
        id="handle for graph_read", sort="plan, question or ongoing",
        begins="when a plan begins", until="when it ends",
    ),
    _t(
        "entities",
        "Things on record that the new records may be about, the nearest first and with the names "
        "of their newest notes. No people are listed.",
        store="cognitive_graph.entities",
    ),
    _t(
        "outcomes_and_corrections",
        "Messages addressed to you may correct an earlier record.",
        store="cognitive_graph.outcomes_and_corrections",
    ),
)
