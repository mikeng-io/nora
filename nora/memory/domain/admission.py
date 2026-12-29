"""Form and scope decisions for a batch of model proposals."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal, cast, get_args

from nora.domain.acquaintances import SAME_PERSON
from nora.domain.doctrine_check import LawRule
from nora.domain.graph_registration import (
    Exposure,
    InputScope,
    SourceKind,
    inherited_scope,
    source_lineage,
)
from nora.domain.lineage import ROW, Lineage, message, unresolved
from nora.memory.domain import graph, told_of
from nora.memory.domain import skill_admission as skills
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    ExposureOrder,
    IdentityAuthor,
    Link,
    MergeEntities,
    PassContext,
    Proposal,
    ProposalFields,
    ResolvedReferences,
    Retire,
    Revise,
    RowFacts,
    SourceReference,
    restricting_inputs,
)
from nora.memory.domain.conditions import IdentityEvent, condition_trigger_field, decode_condition
from nora.memory.domain.date_moves import DATE_MOVE_BOUND, moves_after
from nora.memory.domain.deeds import is_self_act_record, self_act_citation_refusal
from nora.memory.domain.lesson_admission import LessonFormRefusal, LessonInventoryRefusal
from nora.memory.domain.matters import MatterRefusal
from nora.memory.domain.operator_changes import DATED_PART, operator_change
from nora.memory.domain.review_admission import (
    ReviewRefusal,
    claim_evidence_refusal,
    review_operation,
)
from nora.memory.domain.sightings import SightingRefusal, is_sighting, misplaced_sighting
from nora.memory.domain.time_trigger import same_schedule

FormRefusal = Literal[
    "unknown_kind", "unknown_edge_type", "illegal_endpoints", "illegal_basis",
    "illegal_transition", "citation_not_shown", "unrooted_citation", "missing_evidence",
    "invalid_reasoning", "invalid_confidence", "told_without_identity", "wrong_unit",
    "scope_widening", "unresolved_room", "unresolved_identity", "pointer_entity",
    "orphan_entity", "invalid_merge", "trigger_without_evidence", "date_move_bound",
    "occasion_basis",
    "invalid_field", "unbacked_page_reference", "unpollable_watch_target",
    LessonFormRefusal, ReviewRefusal, skills.SkillFormRefusal,
]
WriteRefusal = Literal[
    "stale_base", "credential", "doctrine", "content", "unsafe_page_reference", "not_a_speaker",
    "unresolved_match", "unrecorded_match", "not_open", "closing_evidence_not_met", "series_over",
    "untyped_condition", "duplicate_delivery", "already_delivered", "uncertain_prior",
    "not_this_delivery", "passive_commit_only", "citation_outside_pass", "no_later_delivery",
    "not_a_commit", "room_busy", "occasion_part", "no_answer_due", "not_written_here", "no_weekday",
    "no_day", "asked_aloud",
    LessonInventoryRefusal, "loosens_law", "check_unavailable", "already_graded", "private_words",
    skills.SkillEvidenceRefusal, skills.SkillInventoryRefusal, SightingRefusal, MatterRefusal,
]
RefusalReason = Literal[FormRefusal, WriteRefusal]


@dataclass(frozen=True, slots=True)
class Refusal:
    reason: RefusalReason
    field: str
    citation: str | None = None


@dataclass(frozen=True, slots=True)
class Admitted:
    proposal: Proposal
    row: RowFacts
    links: tuple[Link, ...]
    base: RowFacts | None = None
    survivor: RowFacts | None = None
    owner: str | None = None
    owed_to: str | None = None
    topics: tuple[Admitted, ...] = ()
    #: Its links to what it names, each with the limits of that; what has none; what was made.
    about: tuple[tuple[Link, InputScope], ...] = ()
    unlinked: tuple[str, ...] = ()
    made: Mapping[str, str] = field(default_factory=dict)
    deliveries: tuple[Admitted, ...] = ()
    lesson_evidence_at: datetime | None = None
    #: What the independent check of a lesson or skill went by; its write compares it once more.
    checked_law: tuple[LawRule, ...] | None = None
    skill_rules: skills.SkillRules | None = None

    @property
    def held_lesson(self) -> str | None:
        base = self.base
        if base is not None and base.part in skills.LEARNED_PARTS and base.state == "live":
            return base.id
        return None


class _RefusalError(Exception):
    def __init__(self, reason: RefusalReason, field: str, citation: str | None = None) -> None:
        self.refusal = Refusal(reason, field, citation)


_CREATE_BASIS = {"claim": "inferred", "entity": "inferred", "intention": "committed"}
_OCCASIONS = {
    "called": ("committed",),
    "proactive": ("committed",),
    "wake": ("committed", "inferred"),
    "operator": ("inferred",),
    "review": ("inferred",),
    "recognition": ("inferred",),
}
_OCCASION_PARTS = {"operator": frozenset({DATED_PART}), "review": frozenset({"grade"})}
_REVISION_STATES = {
    "claim": ("live", "superseded", "awaiting_weighing"),
    "entity": ("admitted", "merged"),
    "intention": ("open", "superseded"),
    "edge": ("live", "superseded"),
}
_RETIRE_STATES = {
    "claim": ("live", "awaiting_weighing", "superseded"),
    "entity": ("admitted", "merged"),
    "intention": ("open", "superseded"),
    "edge": ("live", "superseded"),
}
_ENDINGS = {"achieve": get_args(graph.AchieveEnding),
            "maintain": get_args(graph.MaintainEnding)}
_SPEECH_SOURCES = frozenset({"messages", "message_edit", "message_reaction"})
_SOURCE_LINKS = frozenset({"draws_on", "rests_on", "serves", "grades"})


def fields(proposal: Proposal) -> ProposalFields:
    return proposal.replacement if isinstance(proposal, Revise) else proposal


def _links(proposal: ProposalFields) -> tuple[Link, ...]:
    if isinstance(proposal, AddEdge):
        return (
            Link(
                type=proposal.type,
                source=proposal.source,
                target=proposal.target,
                basis=proposal.basis,
                reasoning=proposal.reasoning,
                confidence=proposal.confidence,
            ),
        )
    if isinstance(proposal, (CreateClaim, CreateEntity, CreateIntention)):
        return proposal.links
    return ()


def row_references(proposal: Proposal) -> frozenset[str]:
    data = fields(proposal)
    ids = {data.id, *data.citations}
    for link in _links(data):
        ids.update((link.source, link.target))
    if isinstance(data, CreateClaim):
        ids.update(one.same_as for one in data.entities if one.same_as is not None)
    if isinstance(proposal, (Revise, Retire)):
        ids.add(proposal.base)
    if isinstance(proposal, Retire) and proposal.confirmed_by is not None:
        ids.add(proposal.confirmed_by)
    if isinstance(proposal, MergeEntities):
        ids.update((proposal.source, proposal.survivor))
    return frozenset(ids)


def topic_targets(proposal: Proposal) -> tuple[str, ...]:
    data = fields(proposal)
    if not isinstance(data, (CreateClaim, CreateIntention)) or not data.citations:
        return ()
    return tuple(dict.fromkeys(
        link.target for link in data.links if link.type == "about" and link.source == data.id
    ))


def pending_topics(proposals: Mapping[int, Proposal]) -> dict[str, int]:
    targets = {target for proposal in proposals.values() for target in topic_targets(proposal)}
    return {
        data.id: index
        for index, proposal in proposals.items()
        if isinstance(data := fields(proposal), CreateEntity)
        and not data.links and data.id in targets
    }


def decide_admission(
    proposal: Proposal,
    context: PassContext,
    shown: Collection[str],
    rows: Mapping[str, RowFacts],
    refs: ResolvedReferences,
    *,
    watch_kinds: Collection[str] = (),
    topics: Iterable[Proposal] = (),
) -> Admitted | Refusal:
    """Decide a proposal with the evidenced topics it can bring into existence."""
    facts = dict(rows)
    available = set(shown)
    admission = _Admission(context, available, facts, refs, watch_kinds)
    try:
        data = fields(proposal)
        targets = frozenset(topic_targets(proposal))
        choices = []
        for topic in topics:
            topic_data = fields(topic)
            if not isinstance(data, (CreateClaim, CreateIntention)) or (
                not isinstance(topic_data, CreateEntity) or topic_data.id not in targets
                or topic_data.id in available
            ):
                continue
            evidence = admission._citations(data, data.kind)
            choice = admission.decide(topic, topic_evidence=evidence)
            choices.append(choice)
            available.add(choice.row.id)
            facts[choice.row.id] = choice.row
        return replace(admission.decide(proposal), topics=tuple(choices))
    except _RefusalError as exc:
        return exc.refusal


class _Admission:
    def __init__(
        self,
        context: PassContext,
        shown: set[str],
        rows: Mapping[str, RowFacts],
        refs: ResolvedReferences,
        watch_kinds: Collection[str],
    ) -> None:
        self.context = context
        self.shown = shown
        self.rows = rows
        self.refs = refs
        self.watch_kinds = watch_kinds

    def decide(self, proposal: Proposal, *, topic_evidence: tuple[RowFacts, ...] = ()) -> Admitted:
        data = fields(proposal)
        if not isinstance(
            data, (CreateClaim, CreateEntity, CreateIntention, AddEdge, Retire, MergeEntities)
        ):
            raise _RefusalError("unknown_kind", "kind")
        if not data.id or data.id in self.rows:
            raise _RefusalError("invalid_field", "id")
        if data.scope.unit != self.context.unit:
            raise _RefusalError("wrong_unit", "unit")
        if self.context.occasion == "review" and not review_operation(proposal):
            raise _RefusalError("occasion_basis", "basis")
        base, survivor = self._transition(proposal)
        by_operator = self.context.occasion == "operator"
        if by_operator and not operator_change(proposal, base, self.context, self.rows):
            raise _RefusalError("occasion_basis", "basis")
        wanted: str | None
        if isinstance(data, Retire) and base is not None:
            kind, wanted = base.kind, base.basis
        elif isinstance(data, MergeEntities):
            kind, wanted = "edge", "inferred"
        elif isinstance(data, (CreateClaim, CreateEntity, CreateIntention, AddEdge)):
            kind, wanted = data.kind, _CREATE_BASIS.get(data.kind)
        else:
            raise _RefusalError("illegal_transition", "base")
        if wanted is not None and data.basis != wanted:
            raise _RefusalError("illegal_basis", "basis")
        if data.basis not in _OCCASIONS.get(self.context.occasion, ()):
            if isinstance(data, AddEdge) and data.basis not in get_args(graph.GraphBasis):
                raise _RefusalError("illegal_basis", "basis")
            raise _RefusalError("occasion_basis", "basis")
        parts = _OCCASION_PARTS.get(self.context.occasion)
        if (isinstance(data, CreateClaim) and parts is not None
                and data.part not in parts) or misplaced_sighting(proposal, self.context, base):
            raise _RefusalError("occasion_part", "part")
        evidence = self._citations(data, base.kind if survivor and base else kind)
        if echo_id := self_act_citation_refusal(data, evidence, base, self.rows):
            raise _RefusalError("echo", "citations", echo_id)
        unit_pass = self.context.room is None
        sourced_row = unit_pass and isinstance(data, (CreateClaim, CreateEntity, CreateIntention))
        if isinstance(data, CreateClaim) and (not unit_pass or data.part == "grade") and (
            claim_refusal := claim_evidence_refusal(data, self.context, self.rows, self.shown,
                                                   evidence)
        ):
            raise _RefusalError(*claim_refusal)
        if isinstance(data, MergeEntities) and not evidence:
            raise _RefusalError("invalid_merge", "citations")
        grounding = (*evidence, *topic_evidence)
        if not sourced_row and not isinstance(data, AddEdge):
            self._reasoning(data.basis, data.reasoning, data.confidence, grounding)
        owner, owed_to = self._shape(data)
        state = self._state(proposal, kind)
        source_ref = _source_reference(data, grounding)
        candidate = RowFacts(
            data.id, kind, data.basis, state, self.context.unit, source_ref=source_ref,
            form=data.form if isinstance(data, CreateIntention) else None,
        )
        links, endpoints = self._relations(data, candidate, evidence, base, survivor)
        base_is_source = base is not None and (
            base.origin_room is not None or bool(base.lineage.sections)
        )
        sources = tuple(source for source in (
            *grounding,
            *(self.rows[link.target] for link in links
              if link.type in _SOURCE_LINKS and link.source == data.id and link.target != data.id),
            *((base,) if base is not None and base_is_source else ()),
        ) if source.pointer_kind is None)
        if sourced_row:
            if not sources:
                raise _RefusalError("missing_evidence", "citations")
            self._reasoning(
                data.basis, data.reasoning, data.confidence, grounding,
                said=is_sighting(data) or by_operator)
        if (isinstance(data, CreateIntention) and base and not evidence
                and not same_schedule(data.trigger, base.trigger)):
            raise _RefusalError("trigger_without_evidence", "citations")
        date_moves = 0
        if isinstance(data, CreateIntention) and base is not None:
            date_moves = moves_after(base, data, evidence, self.context.ceiling)
            if date_moves > DATE_MOVE_BOUND:
                raise _RefusalError("date_move_bound", "citations")
        if isinstance(data, CreateEntity) and not (
            topic_evidence or (sourced_row and base_is_source)
        ) and (
            not evidence or not any(link.type != "cites" for link in links)
        ):
            raise _RefusalError("orphan_entity", "links")
        inputs = restricting_inputs(
            (*grounding, *endpoints, *((base,) if base is not None else ())))
        if sourced_row:
            sources += told_of.told_in(data, links, self.rows)
        else:
            sources = tuple(
                told_of.as_a_source(data, row) for row in inputs if row.pointer_kind is None)
        row = self._scope(data, kind, state, inputs, sources, base)
        row = replace(
            told_of.with_told_of(data, row, base, links, self.rows),
            source_ref=source_ref,
            identities=self._claim_identities(data, row, base, links),
            date_moves=date_moves,
            dependencies=tuple(
                link.target
                for link in links
                if link.source == row.id and link.type in ("draws_on", "rests_on")
            ),
        )
        lesson_evidence_at = None
        if isinstance(data, CreateClaim) and data.part in skills.LEARNED_PARTS:
            if refusal := skills.learned_form(data.part, data.content, evidence, links,
                                              self.rows, row.id):
                raise _RefusalError(*refusal)
            lesson_evidence_at = max(
                (entry.evidence_at for entry in evidence if entry.evidence_at is not None),
                default=None,
            )
        return Admitted(
            proposal, row, links, base, survivor, owner, owed_to,
            lesson_evidence_at=lesson_evidence_at,
        )

    def _claim_identities(
        self, data: ProposalFields, row: RowFacts, base: RowFacts | None, links: tuple[Link, ...],
    ) -> tuple[str | None, ...]:
        if isinstance(data, Retire) and base is not None and base.kind == "claim":
            return base.identities
        if not isinstance(data, CreateClaim) or self.context.occasion == "review":
            return row.identities
        targets = [self.rows[link.target] for link in links if link.type == "about"]
        people = (target.pointer_ref for target in targets
                  if target.pointer_kind == "identity" and target.pointer_ref is not None)
        inherited = base.identities if base and not data.replace_about and not targets else ()
        owing = (who for who in (data.owed_by, data.owed_to) if who not in (None, "nora"))
        return tuple(dict.fromkeys((*row.identities, *people, *inherited, *owing)))

    def _get(self, ref: str, field: str, *, reason: FormRefusal) -> RowFacts:
        row = self.rows.get(ref)
        if ref not in self.shown or row is None:
            raise _RefusalError(reason, field)
        if row.unit != self.context.unit:
            raise _RefusalError("wrong_unit", field)
        return row

    def _transition(self, proposal: Proposal) -> tuple[RowFacts | None, RowFacts | None]:
        if isinstance(proposal, MergeEntities):
            source = self._get(proposal.source, "source", reason="invalid_merge")
            target = self._get(proposal.survivor, "survivor", reason="invalid_merge")
            for field, row in (("source", source), ("survivor", target)):
                if row.pointer_kind is not None:
                    raise _RefusalError("pointer_entity", field)
                if (row.kind != "entity" or row.basis != "inferred" or row.state != "admitted"
                        or told_of.acquaintances_in(row.lineage)):  # That is private.
                    raise _RefusalError("invalid_merge", field)
            if source.id == target.id:
                raise _RefusalError("invalid_merge", "survivor")
            return source, target
        if not isinstance(proposal, (Revise, Retire)):
            return None, None
        base = self._get(proposal.base, "base", reason="illegal_transition")
        if base.part == "grade" and self.context.occasion != "operator":
            raise _RefusalError("grade_owned_by_judge", "base")
        if base.pointer_kind is not None:
            raise _RefusalError("pointer_entity", "base")
        states = _REVISION_STATES if isinstance(proposal, Revise) else _RETIRE_STATES
        if base.state not in states.get(base.kind, ()):
            raise _RefusalError("illegal_transition", "base")
        if isinstance(proposal, Revise):
            if getattr(proposal.replacement, "kind", None) != base.kind:
                raise _RefusalError("illegal_transition", "kind")
            if isinstance(proposal.replacement, CreateClaim) and (
                proposal.replacement.part != base.part
            ):
                raise _RefusalError("illegal_transition", "part")
            if isinstance(proposal.replacement, CreateIntention) and (
                proposal.replacement.form != base.form
            ):
                raise _RefusalError("illegal_transition", "form")
        elif proposal.expected_kind is not None and base.kind != proposal.expected_kind:
            raise _RefusalError("illegal_transition", "kind")
        elif base.kind == "intention":
            if proposal.ending not in _ENDINGS.get(base.form or "", ()):
                raise _RefusalError("illegal_transition", "ending")
        elif proposal.ending is not None:
            raise _RefusalError("illegal_transition", "ending")
        return base, None

    @staticmethod
    def _state(proposal: Proposal, kind: graph.Kind) -> str:
        if isinstance(proposal, Retire):
            return "ended" if kind == "intention" else "retired"
        return {"entity": "admitted", "intention": "open"}.get(kind, "live")

    def _citations(self, data: ProposalFields, kind: graph.Kind) -> tuple[RowFacts, ...]:
        evidence = tuple(
            self._get(ref, "citations", reason="citation_not_shown")
            for ref in dict.fromkeys(data.citations)
        )
        for row in evidence:
            self._check_citation(kind, data.basis, row, "citations")
        return evidence

    def _check_citation(self, kind: str, basis: str, row: RowFacts, field: str) -> None:
        if kind == "claim" and row.table == "nora_act_outcome" and row.author == "nora":
            raise _RefusalError("echo", field, row.id)
        if is_self_act_record(row) and kind != "claim":
            raise _RefusalError("echo", field, row.id)
        if not graph.endpoints_legal("cites", kind, row.kind) or not graph.cites_legal(
            basis, graph.Cited(row.kind, row.basis)
        ):
            raise _RefusalError("unrooted_citation", field, row.id)
        pending = list(row.dependencies)
        seen = {row.id}
        while pending:
            ref = pending.pop()
            if ref in seen:
                continue
            seen.add(ref)
            reached = self.rows.get(ref)
            if (
                reached is None
                or reached.unit != self.context.unit
                or (reached.basis not in ("observed", "computed"))
            ):
                raise _RefusalError("unrooted_citation", field, row.id)
            pending.extend(reached.dependencies)

    @staticmethod
    def _reasoning(
        basis: str,
        reasoning: str | None,
        confidence: str | None,
        evidence: tuple[RowFacts, ...], *, said: bool = False,
    ) -> None:
        if (basis == "inferred" and reasoning not in get_args(graph.Reasoning)) or (
            basis != "inferred" and reasoning is not None
        ):
            raise _RefusalError("invalid_reasoning", "reasoning")
        if (basis == "inferred" and confidence not in get_args(graph.Confidence)) or (
            basis != "inferred" and confidence is not None
        ):
            raise _RefusalError("invalid_confidence", "confidence")
        if reasoning == "told" and not said and not any(
            row.kind == "item"
            and row.source in _SPEECH_SOURCES
            and isinstance(row.author, IdentityAuthor)
            for row in evidence
        ):
            raise _RefusalError("told_without_identity", "citations")

    def _identity(self, ref: str, field: str) -> str:
        value = self.refs.identities.get(ref)
        if value is None:
            raise _RefusalError("unresolved_identity", field)
        return value

    def _shape(self, data: ProposalFields) -> tuple[str | None, str | None]:
        if isinstance(data, CreateEntity):
            if data.pointer_kind is not None or data.pointer_ref is not None:
                raise _RefusalError("pointer_entity", "pointer_kind")
            if not data.name.strip():
                raise _RefusalError("invalid_field", "name")
        if isinstance(data, CreateClaim):
            prediction = data.prediction is not None
            window = data.window_end is not None
            if (
                data.content is None
                or data.part not in get_args(graph.ClaimPart) or (
                    (data.grade is not None) != (data.part == "grade"))
                or ((prediction, window) != ((data.part == "guess"), (data.part == "guess")))
            ):
                raise _RefusalError("invalid_field", "claim")
        if isinstance(data, CreateIntention):
            self._intention_shape(data)
            return self._identity(data.owner, "owner"), self._identity(data.owed_to, "owed_to")
        return None, None

    @staticmethod
    def _intention_shape(data: CreateIntention) -> None:
        if not isinstance(data.content, str) or not data.content.strip():
            raise _RefusalError("invalid_field", "content")
        if data.form not in get_args(graph.IntentionForm):
            raise _RefusalError("invalid_field", "form")
        forms = graph.DoneWhenForm if data.form == "achieve" else graph.ConditionForm
        if data.condition is None:
            raise _RefusalError("invalid_field", "condition")
        if data.condition.form not in get_args(forms) or (
                data.condition.form == "identity_event" and data.form != "achieve"):
            raise _RefusalError("invalid_field", "condition.form")
        if data.condition.value is None:
            raise _RefusalError("invalid_field", "condition.value")
        if data.drop_when and (data.drop_when.form not in get_args(graph.ConditionForm)
                               or data.drop_when.form == "identity_event"):
            raise _RefusalError("invalid_field", "drop_when.form")
        if data.drop_when and data.drop_when.value is None:
            raise _RefusalError("invalid_field", "drop_when.value")
        if data.condition.form == "identity_event":
            event = decode_condition(data.condition.form, data.condition.value)
            if not isinstance(event, IdentityEvent):
                raise _RefusalError("invalid_field", "condition.value")
            if event.text is not None:
                raise _RefusalError("invalid_field", "condition.value.text")
            if data.deadline is None:
                raise _RefusalError("invalid_field", "deadline")
        if data.condition.form == "untyped" and data.form == "achieve" and data.deadline is None:
            raise _RefusalError("invalid_field", "deadline")
        if data.form == "maintain" and (not data.drop_when or data.drop_when.form != "deadline"):
            raise _RefusalError("invalid_field", "drop_when")
        if data.delivery_mode not in get_args(graph.DeliveryMode) or (
            (data.delivery_mode == "choose_moment") != (data.trigger is not None)
        ):
            raise _RefusalError("invalid_field", "trigger")
        if (isinstance(data.trigger, Mapping) and data.trigger.get("kind") == "condition"
                and (field := condition_trigger_field(data.trigger)) is not None):
            raise _RefusalError("invalid_field", field)

    def _scope(
        self,
        data: ProposalFields,
        kind: graph.Kind,
        state: str,
        inputs: tuple[RowFacts, ...],
        sources: tuple[RowFacts, ...],
        base: RowFacts | None,
    ) -> RowFacts:
        scope = data.scope
        room, dm = self.context.room, self.context.room_is_dm
        if base is not None:
            room, dm = base.origin_room, base.room_is_dm
        delivers = isinstance(data, CreateIntention) and data.delivery_mode == "choose_moment"
        unit_pass = self.context.room is None
        infer_room = unit_pass and not delivers and isinstance(
            data, (CreateClaim, CreateEntity, CreateIntention),
        )
        if infer_room:
            rooms = {r.origin_room for r in sources if r.origin_room is not None}
            if rooms:
                rooms.update(
                    entry.origin for r in sources if r.origin_room is None
                    for entry in r.lineage.entries() if entry.origin is not None
                )
            room, dm = next(iter(rooms)) if len(rooms) == 1 else None, False
        answer = self.refs.rooms.get(scope.origin_room) if scope.origin_room is not None else None
        if scope.origin_room is not None and answer is None:
            raise _RefusalError("unresolved_room", "origin_room")
        if answer is not None:
            if answer.unit != self.context.unit:
                raise _RefusalError("wrong_unit", "origin_room")
            if not infer_room:
                room, dm = answer.id, answer.is_dm
        ranked = ExposureOrder
        if scope.exposure is not None and scope.exposure not in ranked:
            raise _RefusalError("invalid_field", "exposure")
        private_rooms = {r.origin_room for r in sources if r.room_is_dm}
        if len(private_rooms) > 1:
            raise _RefusalError("scope_widening", "origin_room")
        if private_rooms:
            room, dm = next(iter(private_rooms)), True
            if room is None:
                raise _RefusalError("unresolved_room", "origin_room")
        if self.context.portal_room not in (None, room):
            # What a pass there writes may hold what was said there: uncited, it would carry it out.
            raise _RefusalError("missing_evidence", "citations")
        if infer_room and answer is not None and answer.id != room:
            raise _RefusalError("scope_widening", "origin_room")
        lineage = Lineage()
        if room is not None and room == self.context.room:
            lineage = Lineage.of({ROW: (unresolved(room) if dm else message(room),)})
        for source in sources:
            lineage = lineage.union(row_lineage(source, unit_pass=unit_pass))
        restrictions = inherited_scope(
            (InputScope(cast(Exposure, r.exposure), r.lineage) for r in inputs),
            build_lineage=lineage,
            minimum="external",
        )
        exposure = scope.exposure or restrictions.exposure
        if ranked.index(exposure) < ranked.index(restrictions.exposure):
            raise _RefusalError("scope_widening", "exposure")
        identities = tuple(self.refs.identities.get(ref) for ref in scope.identities)
        return RowFacts(
            data.id,
            kind,
            data.basis,
            state,
            self.context.unit,
            room,
            dm,
            tuple(ref for ref in dict.fromkeys(identities) if ref != "nora")
            if isinstance(data, CreateIntention) else identities,
            exposure,
            lineage,
            form=data.form if isinstance(data, CreateIntention) else None,
            trigger=data.trigger if isinstance(data, CreateIntention) else None,
            delivery_mode=data.delivery_mode if isinstance(data, CreateIntention) else None,
        )

    def _relations(
        self,
        data: ProposalFields,
        row: RowFacts,
        evidence: tuple[RowFacts, ...],
        base: RowFacts | None,
        survivor: RowFacts | None,
    ) -> tuple[tuple[Link, ...], tuple[RowFacts, ...]]:
        links: tuple[Link, ...]
        endpoints: tuple[RowFacts, ...]
        if isinstance(data, MergeEntities) and base is not None and survivor is not None:
            links = (Link(type="merged_into", source=base.id, target=survivor.id, basis="inferred",
                          reasoning=data.reasoning, confidence=data.confidence),)
            endpoints = (survivor,)
        else:
            links = _links(data)
            if isinstance(data, Retire) and data.confirmed_by is not None:
                trait = self._get(data.confirmed_by, "confirmed_by", reason="illegal_transition")
                if (
                    base is None or base.part != "guess"
                    or trait.part != "trait" or trait.state != "live"
                ):
                    raise _RefusalError("illegal_transition", "confirmed_by")
                links = (Link(type="draws_on", source=row.id, target=trait.id, basis=data.basis,
                              reasoning=data.reasoning, confidence=data.confidence),)
            endpoints = tuple(
                endpoint
                for link in links
                for endpoint in self._relation(data, row, link, evidence)
                if endpoint.id != row.id
            )
        if isinstance(data, CreateClaim) and data.attribute == SAME_PERSON and (
                not told_of.links_two(data, base, links, self.rows)):
            raise _RefusalError("invalid_field", "attribute")
        if evidence:
            src = base.id if survivor is not None and base else row.id
            links += tuple(
                Link(
                    type="cites",
                    source=src,
                    target=target.id,
                    basis=data.basis,
                    reasoning=data.reasoning,
                    confidence=data.confidence,
                )
                for target in evidence
            )
        return links, endpoints

    def _relation(
        self,
        data: ProposalFields,
        row: RowFacts,
        link: Link,
        evidence: tuple[RowFacts, ...],
    ) -> tuple[RowFacts, RowFacts]:
        if link.type not in graph.EDGES:
            raise _RefusalError("unknown_edge_type", "type")
        if link.type == "merged_into" or (link.type == "grades" and (
            not isinstance(data, CreateClaim) or data.part != "grade"
        )) or (
            not isinstance(data, AddEdge)
            and (row.id not in (link.source, link.target) or link.type == "cites")
        ):
            raise _RefusalError("illegal_endpoints", "links")
        source = row if link.source == row.id else self._get(
            link.source, "source", reason="illegal_endpoints")
        target = row if link.target == row.id else self._get(
            link.target, "target", reason="illegal_endpoints")
        if not graph.endpoints_legal(link.type, source.kind, target.kind):
            raise _RefusalError("illegal_endpoints", "target")
        if link.type == "about":
            if isinstance(data, AddEdge):
                allowed = source.kind == "item" or (
                    source.kind == "aggregate" and source.table == "graph_exchange"
                )
                allowed = allowed and target.state == "admitted"
            else:
                allowed = source.id == row.id and row.kind in ("claim", "intention")
            if not allowed:
                raise _RefusalError("illegal_endpoints", "source")
        if link.type == "watches":
            if source.form != "maintain" or source.state != "open":
                raise _RefusalError("illegal_endpoints", "source")
            if (target.state != "admitted" or target.source_ref is None
                    or target.source_ref.kind not in self.watch_kinds):
                raise _RefusalError("unpollable_watch_target", "target")
        if not graph.basis_legal(link.type, link.basis):
            raise _RefusalError("illegal_basis", "basis")
        if link.basis not in _OCCASIONS.get(self.context.occasion, ()):
            raise _RefusalError("occasion_basis", "basis")
        # A deed supports only a claim about Nora, whether cited or rested on.
        if link.type in ("cites", "rests_on") and is_self_act_record(target) and not (
            source.kind == "claim" and source.about_nora_only
        ):
            raise _RefusalError("echo", "target", target.id)
        if link.type == "cites":
            self._check_citation(source.kind, source.basis, target, "target")
            exposure = ExposureOrder
            if exposure.index(source.exposure) < exposure.index(target.exposure) or (
                row_lineage(source).union(row_lineage(target)) != row_lineage(source)
                or (target.room_is_dm and source.origin_room != target.origin_room)
            ):
                raise _RefusalError("scope_widening", "source")
            evidence = (target,)
        # A link inside a new row restricts it in `_scope`; a later edge leaves its source as it is.
        if isinstance(data, AddEdge) and link.type in _SOURCE_LINKS and (
            ExposureOrder.index(source.exposure) < ExposureOrder.index(target.exposure)
            or (target.room_is_dm and source.origin_room != target.origin_room)
            or not told_of.acquaintances_in(target.lineage) <= told_of.acquaintances_in(
                source.lineage)
        ):
            raise _RefusalError("scope_widening", "source")
        if link.type == "rests_on" and not graph.rests_on_legal(
            source.basis, graph.Cited(target.kind, target.basis)
        ):
            raise _RefusalError("illegal_basis", "source")
        self._reasoning(link.basis, link.reasoning, link.confidence, evidence)
        return source, target


def _source_reference(
    data: ProposalFields, evidence: tuple[RowFacts, ...],
) -> SourceReference | None:
    if not isinstance(data, CreateEntity) or data.source_ref is None:
        return None
    reference = data.source_ref
    if reference.kind not in get_args(SourceKind) or not reference.value.strip():
        raise _RefusalError("invalid_field", "source_ref")
    if reference.kind != "page":
        return reference
    # ponytail: a previously fetched URL can contain private text. The watch
    # only repeats the URL that web_fetch already sent.
    for item in evidence:
        if item.state == "live" and item.fetched_url == reference.value:
            return SourceReference("page", item.fetched_url)
    raise _RefusalError("unbacked_page_reference", "source_ref")


def row_lineage(row: RowFacts, *, unit_pass: bool = False) -> Lineage:
    """A row's limits as a row that draws on it inherits them."""
    if row.pointer_kind == "room":
        return row.lineage
    return source_lineage(
        row.table or row.source or row.kind, origin=row.origin_room, lineage=row.lineage,
        unit_pass=unit_pass, is_dm=row.room_is_dm,
        subject=row.identities[0] if len(row.identities) == 1 else None,
        has_place_tag=row.has_place_tag,
    )
