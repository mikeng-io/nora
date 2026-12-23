"""Render the wake agenda and lesson evidence from the same scoped prefetch."""

from collections.abc import Mapping
from types import MappingProxyType

from nora.domain.blocks import ContextBlock, render_group
from nora.domain.composed import compose_body
from nora.domain.graph_stimuli import GraphStimulus, StimulusKind
from nora.domain.identity import room_handle
from nora.memory.adapters.graph_row_render import with_edge_note
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.domain.pass_inputs import WakeInput
from nora.memory.domain.retrieval import RetrievalResult

_ITEM_LABELS: dict[StimulusKind, str] = {
    "new_item": "new_record",
    "failed_act": "failed_action",
    "dependency": "supporting_record_changed",
    "aggregate_crossing": "summary_crossed_threshold",
    "intention_due": "intention_due",
    "review_time": "intention_review_due",
    "valid_to": "record_no_longer_current",
    "deadline": "deadline_reached",
    "watched_source_changed": "watched_source_changed",
    "absence": "expected_record_missing",
    "verdict": "intention_outcome",
    "presence_change": "presence_change",
    "leftovers": "deed",
    "job_outcome": "job_outcome",
}


_CUE_LABELS = (
    ("addresses_nora", "new_record_addressed_to_you"),
    ("self_reference", "new_record_about_the_sender"),
    ("answers_offer", "answer_to_your_offer"),
)


def _change_kind(stimulus: GraphStimulus) -> str:
    if stimulus.asks_children:
        return "parent_ended_revise_or_drop_children"
    if stimulus.kind == "strong_cue":
        return " ".join(label for cue, label in _CUE_LABELS if cue in stimulus.cues) or "new_record"
    return _ITEM_LABELS[stimulus.kind]


def wake_blocks(
    data: WakeInput, result: RetrievalResult, builder: GraphPresentationBlocks,
    anchors: tuple[str, ...],
    stimulus_heads: Mapping[str, str] = MappingProxyType({}),
) -> tuple[tuple[ContextBlock, ...], frozenset[str], tuple[str, ...]]:
    if result.status == "unavailable":
        return (), frozenset(), ()
    rows = {row.graph_id: row for row in result.rows if row.unavailable is None}

    def head_id(stimulus: GraphStimulus) -> str:
        return stimulus_heads.get(stimulus.graph_id, stimulus.graph_id)

    stimuli = tuple(
        stimulus for stimulus in data.stimuli if head_id(stimulus) in rows
        and all(ref in rows for ref in stimulus.item_refs)
        and (stimulus.source != "lesson_tally"
             or rows[head_id(stimulus)].lesson_tally is not None)
    )
    open_intentions = tuple(rows[id_] for id_ in anchors
                            if id_ in rows and rows[id_].kind == "intention"
                            and rows[id_].state == "open")

    def stimulus_rows(stimulus: GraphStimulus) -> str:
        return builder.graph_rows(tuple(
            rows[key] for key in (head_id(stimulus), *stimulus.item_refs)
        ))

    def stimulus_attrs(
        stimulus: GraphStimulus, _: int, *, kind: str | None = None,
    ) -> tuple[tuple[str, str], ...]:
        head = rows[head_id(stimulus)]
        attrs = (
            ("kind", kind or _change_kind(stimulus)), ("time", builder.when(stimulus.eligible_at)),
        )
        if head.room_id:
            return (*attrs, ("room_id", room_handle(head.room_id)))
        if stimulus.room or head.origin_room:
            return attrs
        return (*attrs, ("scope", "unit"))

    remaining = (
        s for s in stimuli if not (
            s.source == "messages" and s.kind in ("new_item", "strong_cue")
            and s.graph_id in data.transcript_claims
        )
    )
    agenda_items = []
    posts_seen = set()
    for stimulus in remaining:
        if rows[head_id(stimulus)].source == "social_item":
            if stimulus.graph_id in posts_seen:
                continue
            posts_seen.add(stimulus.graph_id)
        agenda_items.append(stimulus)
    count = len(data.transcript_claims)
    agenda = []
    if count:
        messages = "message" if count == 1 else "messages"
        agenda.append(
            f"The transcript has {count} new {messages} with a citation handle."
            " Your delivered messages also carry one."
        )
    if agenda_items:
        agenda.extend(render_group("item", stimulus_attrs(s, i), stimulus_rows(s))
                      for i, s in enumerate(agenda_items))
    if open_intentions:
        agenda.append(
            "Open intentions touched by these changes:\n" + builder.graph_rows(open_intentions)
        )
    corrections = tuple(
        s for s in stimuli
        if s.kind == "strong_cue" and s.occurrence == "" and "addresses_nora" in s.cues
        and s.identity not in (None, "nora") and rows[head_id(s)].kind == "item"
    )
    verdicts = tuple(
        s for s in stimuli
        if s.kind == "verdict" and rows[head_id(s)].source == "intention_verdict"
    )
    evidence = "\n".join(render_group(
        "item", stimulus_attrs(s, i, kind="addressed_to_you" if s.kind == "strong_cue" else None),
        stimulus_rows(s),
    ) for i, s in enumerate((*verdicts, *corrections)))
    claimed_verdict_ids = {s.graph_id for s in verdicts}
    previous = tuple(rows[id_] for id_ in anchors
                     if id_ in rows and rows[id_].source == "intention_verdict"
                     and id_ not in claimed_verdict_ids)
    if previous:
        evidence += "\nEarlier outcomes for the same kinds of intentions:\n"
        evidence += builder.graph_rows(previous)
    blocks = (
        ContextBlock(
            name="changes", body=compose_body(with_edge_note("\n".join(agenda), result.rows)),
            when_empty="self_close",
        ),
        ContextBlock(
            name="outcomes_and_corrections",
            body=compose_body(with_edge_note(evidence, result.rows)),
            when_empty="self_close",
        ),
    )
    shown = {head_id(s) for s in stimuli} | {row.graph_id for row in open_intentions}
    shown.update(key for s in stimuli for ref in (head_id(s), *s.item_refs)
                 for key in rows[ref].shown_ids())
    shown.update(key for row in previous for key in row.shown_ids())
    return blocks, frozenset(shown), tuple(s.graph_id for s in stimuli)
