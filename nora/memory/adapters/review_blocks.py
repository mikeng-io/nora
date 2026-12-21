"""Render the review docket with its event and assertion times."""

from collections import defaultdict
from datetime import datetime

from nora.domain.blocks import ContextBlock, render_group
from nora.domain.composed import compose_body
from nora.memory.adapters.graph_row_render import with_edge_note
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.domain.retrieval import RetrievalResult, RetrievedRow
from nora.memory.domain.skill_admission import LEARNED_PARTS


def review_block(
    result: RetrievalResult, builder: GraphPresentationBlocks,
    due: tuple[str, ...], evidence: tuple[tuple[str, str], ...],
) -> tuple[ContextBlock, frozenset[str], tuple[tuple[str, datetime], ...]]:
    row_map = {row.graph_id: row for row in result.rows if row.unavailable is None}
    tallies = {
        row.content["claim_id"]: row.asserted_at for row in row_map.values()
        if row.source == "lesson_tally" and isinstance(row.content, dict)
    }
    docket = tuple(
        (id_, tallies.get(id_, row_map[id_].asserted_at)) for id_ in due
        if id_ in row_map and (row_map[id_].part not in LEARNED_PARTS or id_ in tallies)
    )
    targets: dict[str, list[str]] = defaultdict(list)
    for ref, target in evidence:
        targets[ref].append(target)
    rows = tuple(row_map[id_] for id_ in dict.fromkeys((*due, *targets)) if id_ in row_map)

    def attrs(row: RetrievedRow, _: int) -> tuple[tuple[str, str | None], ...]:
        return (
            ("role", "claim_to_review" if row.graph_id in due else "evidence"),
            ("recorded_at", builder.when(row.asserted_at)),
            ("event_time", builder.when(row.occurred_at or row.asserted_at)),
            ("evidence_for", ", ".join(targets[row.graph_id]) if row.graph_id in targets else None),
        )

    text = "\n".join(render_group("item", attrs(row, i), builder.graph_rows((row,)))
                     for i, row in enumerate(rows))
    details: tuple[tuple[str, str], ...] = (("status", result.status),)
    if result.limits:
        details += (("limit", ", ".join(result.limits)),)
    if result.cause:
        details += (("cause", result.cause),)
    block = ContextBlock(
        name="due_for_review", body=compose_body(with_edge_note(text, rows)),
        attrs=details, when_empty="self_close",
    )
    return block, frozenset(row.graph_id for row in rows), docket
