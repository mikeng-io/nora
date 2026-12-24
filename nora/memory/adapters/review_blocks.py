"""Render the review docket with its event and assertion times."""

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime

from nora.domain.blocks import ContextBlock, render_group
from nora.domain.composed import compose_body
from nora.domain.identity import room_handle
from nora.domain.lineage import split_room
from nora.domain.prompt import escape
from nora.memory.adapters.graph_row_render import with_edge_note
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.adapters.review_anchors import SourceRecord
from nora.memory.app.act_scope import graph_handles
from nora.memory.domain.retrieval import RetrievalResult, RetrievedRow
from nora.memory.domain.skill_admission import LEARNED_PARTS


def review_block(
    result: RetrievalResult, builder: GraphPresentationBlocks,
    due: tuple[str, ...], evidence: tuple[tuple[str, str], ...],
    sources: Mapping[str, SourceRecord],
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
            ("source_check", "no record found after its window that shows its source was working"
             if row.part == "guess" and row.graph_id not in sources else None),
        )

    checked: dict[SourceRecord, list[str]] = defaultdict(list)
    for id_, _ in docket:
        if id_ in sources:
            checked[sources[id_]].append(id_)
    text = "\n".join((
        *(render_group("item", attrs(row, i), builder.graph_rows((row,)))
          for i, row in enumerate(rows)),
        *(_source_item(record, guesses, builder) for record, guesses in checked.items()),
    ))
    details: tuple[tuple[str, str], ...] = (("status", result.status),)
    if result.limits:
        details += (("limit", ", ".join(result.limits)),)
    if result.cause:
        details += (("cause", result.cause),)
    block = ContextBlock(
        name="due_for_review", body=compose_body(with_edge_note(text, rows)),
        attrs=details, when_empty="self_close",
    )
    shown = frozenset((*(row.graph_id for row in rows), *(r.graph_id for r in checked)))
    return block, shown, docket


def _source_item(
    record: SourceRecord, guesses: list[str], builder: GraphPresentationBlocks,
) -> str:
    """State what the record proves and leave out its content, which proves something else."""
    handles = graph_handles({record.graph_id, *guesses})
    if record.kind == "exchange":
        source = split_room(record.subject)[0]
        what = f"Messages in {room_handle(record.subject)}"
    else:
        source, what = "location", f"A stay of {record.subject}"
    span = f"from {builder.when(record.began)} to {builder.when(record.ended)}"
    return render_group("item", (
        ("role", "source_was_working"),
        ("source_checked_for", ", ".join(handles[id_] for id_ in guesses)),
    ), escape(
        f"[{handles[record.graph_id]}] {what} {span}. This shows only that the {source} source "
        "was working after the window ended. It does not show whether what was predicted happened."
    ))
