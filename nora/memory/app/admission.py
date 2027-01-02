"""Protect model output, decide its form, and commit only admitted proposals."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import fields as data_fields
from dataclasses import is_dataclass, replace
from urllib.parse import unquote
from uuid import uuid4
from zoneinfo import ZoneInfo

from nora.agent.egress import (
    LeakGuard,
    kept_in_portal,
    scan_identifiers,
    scan_reply,
)
from nora.agent.security import looks_like_coordinate
from nora.domain.doctrine_check import LawRule
from nora.domain.lineage import SAID, split_room
from nora.memory.app.act_scope import resolve_graph_handle
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.app.events import IntentionEvents
from nora.memory.app.lesson_review import LessonReview, SkillReview
from nora.memory.domain.admission import (
    Admitted,
    Refusal,
    decide_admission,
    fields,
    pending_topics,
    row_lineage,
    row_references,
    topic_targets,
)
from nora.memory.domain.admission_ports import (
    AdmissionResult as AdmissionResult,
)
from nora.memory.domain.admission_ports import (
    AdmissionStore,
    AdmissionUnavailableError,
    AdmissionWriteRefusedError,
    NewMatter,
    RoomSlots,
    Stored,
)
from nora.memory.domain.admission_ports import (
    Unavailable as Unavailable,
)
from nora.memory.domain.admission_proposals import (
    AddEdge,
    AnswerDeed,
    CloseIntention,
    CreateClaim,
    CreateIntention,
    ExposureOrder,
    IdentityAuthor,
    MergeEntities,
    PassContext,
    Proposal,
    ProposalFields,
    ResolvedReferences,
    Retire,
    Revise,
    RoomReference,
    RowFacts,
    SourceReference,
    keep_condition,
)
from nora.memory.domain.asked_change import (
    as_said_there,
    changed_row,
    from_elsewhere,
    keeps_scope,
    names_another_chat,
    unasked_in_private,
)
from nora.memory.domain.conditions import (
    ItemMatch,
    decode_condition_trigger,
    location_trigger,
    trigger_entity,
    trigger_identity,
    trigger_places,
)
from nora.memory.domain.matters import MATTERS, same_company
from nora.memory.domain.put_right import UNNEEDED, put_right
from nora.memory.domain.revisions import left_unsaid, with_owed, with_what_it_keeps
from nora.memory.domain.skill_admission import SKILL_PART, SkillRules
from nora.memory.domain.write_engine import WriteContext
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate, span

_PROPOSAL_KINDS: dict[type, str] = {
    CreateClaim: "create_claim",
    CreateIntention: "create_intention",
    Revise: "revise",
    Retire: "retire",
    AddEdge: "add_edge",
    MergeEntities: "merge_entities",
    CloseIntention: "close_intention",
    AnswerDeed: "answer_deed",
}


class AdmissionService:
    def __init__(
        self,
        store: AdmissionStore,
        identity: AdmissionIdentity,
        leak_guard: LeakGuard,
        *,
        content_checks: bool, room_slots: RoomSlots, zone: ZoneInfo,
        watch_kinds: Collection[str] = (),
        lesson_review: LessonReview | None = None,
        skill_rules: Callable[[], SkillRules] | None = None,
        metrics: Metrics | None = None,
        events: IntentionEvents | None = None,
    ) -> None:
        self._store = store
        self.zone = zone  # where a day begins and ends, and what a time without an offset is of
        self._events = events or IntentionEvents(identity, zone=zone)
        self._identity = identity
        self._leak_guard = leak_guard
        self._content_checks = content_checks
        self._room_slots = room_slots
        self._watch_kinds = watch_kinds
        self._lesson_review = lesson_review
        self._skill_rules = skill_rules
        self._skill_review = (
            SkillReview(lesson_review, skill_rules)
            if lesson_review is not None and skill_rules is not None else None
        )
        self._metrics = metrics

    @property
    def takes_events(self) -> bool:
        """Whether an intention may say when and where what it is about takes place."""
        return self._events.writable

    @property
    def rooms(self) -> AdmissionIdentity:
        """What a delivery room may be shown now, read as admission reads it."""
        return self._identity

    async def waits_on_offer(self, unit: str, intention: str) -> bool:
        """Whether an open intention of the unit waits for an offer; raises when not to be told."""
        return await self._store.waits_on_offer(unit, intention)

    async def confirmed(self, context: PassContext, proposal: Proposal) -> bool:
        witness = proposal.witness if isinstance(proposal, CloseIntention) else None
        return await self._store.confirmed(context, fields(proposal).id, witness)

    async def admit(
        self,
        proposals: Iterable[Proposal],
        context: PassContext,
        shown: Iterable[str],
    ) -> AdmissionResult:
        """Process each proposal once, with only confirmed writes visible to its siblings."""
        items = tuple(proposals)
        with span("cognition.admit", **{
            "nora.unit": context.unit, "nora.occasion": context.occasion,
            "nora.cognition.proposals": len(items),
        }):
            result = await self._admit(items, context, shown)
            self._record_outcomes(items, result.outcomes)
            return result

    async def check_grade(
        self, grade: CreateClaim, context: PassContext, shown: Iterable[str],
    ) -> Refusal | Unavailable | None:
        """Why `admit` would not store this grade now, by the same path. It writes nothing."""
        if refusal := self._protect(grade):
            return refusal
        try:
            current = await self._context(context)
        except AdmissionUnavailableError as exc:
            return Unavailable(grade.id, exc.commit_uncertain)
        if isinstance(current, Refusal):
            return current
        outcome, _ = await self._try(grade, current, set(shown), set(), write=False)
        return None if isinstance(outcome, Stored) else outcome

    def _record_outcomes(
        self, proposals: tuple[Proposal, ...],
        outcomes: tuple[Stored | Refusal | Unavailable, ...],
    ) -> None:
        admitted = refused = unavailable = 0
        for proposal, outcome in zip(proposals, outcomes, strict=True):
            kind = _PROPOSAL_KINDS.get(type(proposal), "other")
            if isinstance(outcome, Stored):
                admitted += 1
                label = "admitted"
            elif isinstance(outcome, Refusal) and outcome.reason in UNNEEDED:
                label = "unneeded"
            elif isinstance(outcome, Refusal):
                refused += 1
                label = "refused"
                if self._metrics is not None:
                    self._metrics.inc("nora_cognition_refused_total",
                                      verb=kind, rule=outcome.reason)
            else:
                unavailable += 1
                label = "unavailable"
            if self._metrics is not None:
                self._metrics.inc("nora_cognition_admission_total", kind=kind, outcome=label)
        annotate(**{
            "nora.cognition.admitted": admitted,
            "nora.cognition.refused": refused,
            "nora.cognition.unavailable": unavailable,
        })

    async def _admit(
        self,
        proposals: tuple[Proposal, ...],
        context: PassContext,
        shown: Iterable[str],
    ) -> AdmissionResult:
        screened = [self._protect(proposal) for proposal in proposals]
        try:
            context_or_refusal = await self._context(context)
        except AdmissionUnavailableError as exc:
            unavailable = tuple(
                refusal or Unavailable(fields(proposal).id, exc.commit_uncertain)
                for proposal, refusal in zip(proposals, screened, strict=True)
            )
            return AdmissionResult(unavailable, (), ())
        if isinstance(context_or_refusal, Refusal):
            refused = tuple(refusal or context_or_refusal for refusal in screened)
            return AdmissionResult(refused, (), ())
        context = context_or_refusal
        shown_ids = set(shown)
        unknown: set[str] = set()
        outcomes: dict[int, Stored | Refusal | Unavailable] = {
            index: refusal for index, refusal in enumerate(screened) if refusal is not None
        }
        pending = pending_topics({
            index: proposal for index, proposal in enumerate(proposals) if index not in outcomes
        })
        created_claims = {entry.id for entry in proposals if isinstance(entry, CreateClaim)}
        promotions = {
            index for index, entry in enumerate(proposals)
            if isinstance(entry, Retire) and entry.confirmed_by in created_claims
        }
        deferred = set(pending.values()) | promotions
        for index, proposal in enumerate(proposals):
            if index in outcomes or index in deferred:
                continue
            topics = tuple(
                proposals[pending[key]] for key in topic_targets(proposal) if key in pending
            )
            outcome, related = await self._try(proposal, context, shown_ids, unknown, topics)
            outcomes[index] = outcome
            if isinstance(outcome, Unavailable) and outcome.commit_uncertain:
                unknown.add(outcome.id)
                if isinstance(proposal, (Revise, Retire)):
                    unknown.add(proposal.base)
                elif isinstance(proposal, MergeEntities):
                    unknown.add(proposal.source)
                for topic in related:
                    unknown.add(topic.id)
                    if topic.base is not None:
                        unknown.add(topic.base)
                    outcomes[pending.pop(topic.id)] = Unavailable(topic.id, commit_uncertain=True)
            if isinstance(outcome, Stored):
                shown_ids.update((outcome.id, *outcome.other_deliveries))
                for topic in related:
                    shown_ids.add(topic.id)
                    outcomes[pending.pop(topic.id)] = topic
        for index in pending.values():
            outcomes[index], _ = await self._try(proposals[index], context, shown_ids, unknown)
        for index in sorted(promotions - outcomes.keys()):
            outcomes[index], _ = await self._try(proposals[index], context, shown_ids, unknown)
        ordered = tuple(outcomes[index] for index in range(len(proposals)))
        revisions = tuple(outcome for proposal, outcome in zip(proposals, ordered, strict=True)
                          if isinstance(proposal, Revise) and isinstance(outcome, Stored))
        retirements = tuple(outcome for proposal, outcome in zip(proposals, ordered, strict=True)
                            if isinstance(proposal, Retire) and isinstance(outcome, Stored))
        return AdmissionResult(ordered, revisions, retirements)

    async def _read(
        self, unit: str, ids: frozenset[str], data: ProposalFields,
    ) -> dict[str, RowFacts]:
        """The rows, marked where an active member wrote a message that may teach Nora."""
        rows = await self._store.read(unit, ids)
        lesson = isinstance(data, CreateClaim) and data.part == "lesson"
        plain = [key for key in data.citations if lesson and key in rows
                 and rows[key].table == "messages" and not rows[key].aimed_at_nora]
        after = await self._store.said_next(unit, plain) if plain else ()
        marked = dict(rows)
        for key, row in rows.items():
            author = row.author
            if ((row.aimed_at_nora or key in after) and isinstance(author, IdentityAuthor)
                    and await self._identity.is_active_member(author.id, unit)):
                marked[key] = replace(row, author_member=True, after_own_word=key in after)
        return marked

    async def _context(self, context: PassContext) -> PassContext | Refusal:
        if self._identity.resolve_admission_unit(context.unit) is None:
            return Refusal("wrong_unit", "unit")
        if context.room is None:
            return context
        room = await self._identity.room(context.room, context.unit)
        if room is None:
            return Refusal("unresolved_room", "origin_room")
        if room.unit != context.unit:
            return Refusal("wrong_unit", "origin_room")
        return replace(context, room=room.id, room_is_dm=context.room_is_dm or room.is_dm)

    async def _try(
        self,
        proposal: Proposal,
        context: PassContext,
        shown: set[str],
        unknown: set[str],
        topics: tuple[Proposal, ...] = (),
        *, write: bool = True,
    ) -> tuple[Stored | Refusal | Unavailable, tuple[Stored, ...]]:
        data = fields(proposal)
        if not isinstance(data, ProposalFields):
            return Refusal("unknown_kind", "kind"), ()
        ids = frozenset().union(*(row_references(part) for part in (proposal, *topics)))
        if ids & unknown:
            return Unavailable(data.id, commit_uncertain=False), ()
        if isinstance(proposal, CloseIntention):
            if context.occasion in {"operator", "review", "recognition"}:
                return Refusal("occasion_basis", "basis"), ()
            return await self._close(proposal, context, shown), ()
        if isinstance(proposal, AnswerDeed):
            if context.occasion != "wake":
                return Refusal("occasion_basis", "basis"), ()
            return await self._answer_deed(proposal, context, shown), ()
        destinations = data.rooms if isinstance(data, CreateIntention) else ()
        if isinstance(data, CreateIntention) and destinations and (
            not isinstance(proposal, CreateIntention) or data.delivery_mode != "choose_moment"
        ):
            return Refusal("invalid_field", "rooms"), ()
        principals = _principals(data)
        related: tuple[Stored, ...] = ()
        inputs = (data, *(fields(topic) for topic in topics))
        try:
            rooms, identities = await self._identity.references(
                context.unit,
                rooms=(*destinations, *(part.scope.origin_room for part in inputs
                                       if part.scope.origin_room is not None)),
                identities=tuple(ref for part in inputs for ref in part.scope.identities),
                principals=principals,
            )
            # A short graph handle must never redirect an existing identity ID.
            entities = {
                ref: resolve_graph_handle(ref, allow_prefix=False)
                for ref in principals if identities.get(ref) is None
            }
            readable = frozenset(ids.union(entities.values()) & shown)
            rows = await self._read(context.unit, readable, data)
            for ref, key in entities.items():
                row = rows.get(key)
                if (key in readable and row is not None and row.unit == context.unit
                        and row.kind == "entity" and row.state == "admitted"
                        and row.pointer_kind in ("identity", "nora") and row.pointer_ref):
                    identities[ref] = ("nora" if row.pointer_kind == "nora" else
                                       await self._identity.identity(row.pointer_ref))
            proposal, unknown = with_owed(proposal, identities, rows)
            proposal = with_what_it_keeps(proposal, rows, self.zone)
            proposal, fixed = put_right(proposal, rows, shown, context, identities, self.zone)
            busy: dict[str, bool] = {}
            place, base = context, None
            if from_elsewhere(rows.get(changed_row(proposal)), context):
                base = rows[changed_row(proposal)]
                if refusal := (await self._not_theirs_to_ask(base, context)
                               or _unfit_request(data, rows, context, base)):
                    return refusal, ()
                place, rows = as_said_there(base, context, rows)
            if context.occasion == "wake":
                subject = (proposal.base if isinstance(proposal, (Revise, Retire))
                           else data.source if isinstance(data, AddEdge) else None)
                if subject is not None and (
                    refusal := await self._wake_room(rows.get(subject), busy)
                ):
                    return refusal, ()
            choice = await self._choose(
                proposal, place, shown, rows, ResolvedReferences(rooms, identities), topics,
                context.asker)
            if isinstance(choice, Refusal):
                return choice, ()
            choice = await self._events.settle(choice, rows, identities)
            if isinstance(choice, Refusal):
                return choice, ()
            choice, repeats = await self._keep_limits(choice, context, shown)
            if refusal := await self._same_matter(proposal, choice, context):
                return refusal, ()
            if base is not None and not keeps_scope(choice.row, base):
                return Refusal("scope_widening", "citations"), ()
            if context.occasion == "wake" and (
                refusal := await self._wake_rooms(choice, rows, busy)
            ):
                return refusal, ()
            references = [part.row.source_ref for part in (choice, *choice.topics)]
            references.extend(
                rows[link.target].source_ref
                for link in choice.links if link.type == "watches" and link.target != choice.row.id
            )
            if any(_unsafe_page(ref) for ref in references):
                return Refusal("unsafe_page_reference", "source_ref"), ()
            checked_law = await self._learned_check(data, choice, rows, context)
            if isinstance(checked_law, Refusal):
                return checked_law, ()
            stored = Stored(
                choice.row.id, choice.base.id if choice.base is not None else None,
                tuple(extra.row.id for extra in choice.deliveries), *left_unsaid(proposal),
                unknown_people=unknown, repeats=repeats)
            related = tuple(Stored(t.row.id, t.base.id if t.base else None) for t in choice.topics)
            if not write:
                if isinstance(data, CreateClaim) and data.part == "grade":
                    await self._store.check_grade(context.unit, data)
                return stored, related
            outcome = await self._store.writes.write(
                WriteContext.of_pass(context, shown),
                replace(choice, checked_law=checked_law, skill_rules=self._rules_for(data)),
            )
        except AdmissionWriteRefusedError as exc:
            return exc.refusal, ()
        except AdmissionUnavailableError as exc:
            return Unavailable(data.id, exc.commit_uncertain), related
        if isinstance(outcome, Refusal):
            return outcome, ()
        if isinstance(outcome, Unavailable):
            return outcome, related
        return replace(stored, trigger=outcome.trigger, put_right=fixed), related

    async def _keep_limits(
        self, choice: Admitted, context: PassContext, shown: set[str],
    ) -> tuple[Admitted, tuple[str, ...]]:
        """Each row at the limits of the closed first-hand rows it repeats, and those rows."""
        if context.occasion not in ("wake", "review") or context.room is not None:
            return choice, ()
        kept, repeats, topics = [], set[str](), len(choice.topics) + 1
        for part in (choice, *choice.topics, *choice.deliveries):
            row = part.row
            rooms = {r for r in (row.origin_room, *(e.origin for e in row.lineage.entries())) if r}
            texts = await self._store.repeated(context, shown, part, rooms)
            readers = [replace(one, told=frozenset()) for one in await self._identity.clearances(
                row.unit, rooms)] if texts else []
            bare = replace(row, lineage=row.lineage.plain())
            told = [text for text in texts if _narrowed(bare, [text]) != bare and not (
                text.exposure == "external" and any(one.permits(
                    row_lineage(text, unit_pass=True).to_json(), origin=text.origin_room,
                    source=text.table or text.kind, record=text.id) for one in readers))]
            if told or any(source.subject != SAID for text in texts
                           for source in row_lineage(text, unit_pass=True).entries()):
                row = bare  # It is not known to rest on words alone.
            if told:  # An intention may still be delivered.
                row = (replace(row, exposure="internal") if row.kind == "intention"
                       else _narrowed(row, told))
                repeats.update(text.id for text in told)
            kept.append(replace(part, row=row))
        return replace(kept[0], topics=tuple(kept[1:topics]),
                       deliveries=tuple(kept[topics:])), tuple(sorted(repeats))

    async def _same_matter(
        self, proposal: Proposal, choice: Admitted, context: PassContext,
    ) -> Refusal | None:
        # A new matter is refused where one of some of the same people is open that ends on its day
        # or, where one of them has no end, sounds like it. Its writer may say what sets it apart.
        if (not isinstance(proposal, CreateClaim) or proposal.sort not in MATTERS
                or proposal.apart):
            return None
        mine, note = choice.row, str(proposal.content or "")
        held = await self._store.matters_like(
            mine.unit, context.clock, NewMatter(
                proposal.sort, proposal.title or note[:80], f"{proposal.summary or ''} {note}",
                proposal.valid_to))
        for id_, row in held.items():
            # What was said in a direct room is no reason to hold a matter back in another.
            if row.room_is_dm == mine.room_is_dm and (
                not mine.room_is_dm or row.origin_room == mine.origin_room
            ) and same_company(mine.identities, mine.origin_room, row.identities,
                               row.origin_room):
                return Refusal("same_matter", "sort", id_)
        return None

    async def _learned_check(
        self, data: ProposalFields, choice: Admitted, rows: Mapping[str, RowFacts],
        context: PassContext,
    ) -> Refusal | tuple[LawRule, ...] | None:
        """A lesson or learned skill passes its inventory and the independent check, else None."""
        if not isinstance(data, CreateClaim) or data.part not in ("lesson", SKILL_PART):
            return None
        if data.part == SKILL_PART:
            if self._skill_review is None:
                return Refusal("check_unavailable", "content")
            return await self._skill_review.review(
                self._store, data, choice, rows, context, self._identity.is_active_member)
        if self._lesson_review is None or not isinstance(data.content, str):
            return Refusal("check_unavailable", "content")
        return await self._lesson_review.review(
            self._store, data.content, data.citations,
            choice.held_lesson, choice.lesson_evidence_at, context,
        )

    def _rules_for(self, data: ProposalFields) -> SkillRules | None:
        """The budget a skill's write re-checks under the unit lock; None refuses it there."""
        if self._skill_rules is None or not (
            isinstance(data, CreateClaim) and data.part == SKILL_PART
        ):
            return None
        try:
            return self._skill_rules()
        except Exception:  # noqa: BLE001 - an unreadable catalogue fails closed
            return None

    async def _event_room(self, value: object, unit: str, asker: str | None) -> object:
        """The event with its room by its key, or None for no room, or none that `asker` sees."""
        if not isinstance(value, Mapping):
            return value
        key = value.get("room")
        if not isinstance(key, str) or not key.startswith("room:"):
            return value
        platform = value.get("platform")
        if not isinstance(platform, str):
            return None
        room = await self._identity.room(key, unit, platform=platform.casefold())
        if room is None or (asker and not await self._identity.may_see(room.id, asker)):
            return None
        network, _, conversation = room.id.partition(":")
        return {**value, "platform": network, "room": conversation}

    async def _choose(
        self, proposal: Proposal, context: PassContext, shown: set[str],
        rows: Mapping[str, RowFacts], refs: ResolvedReferences, topics: tuple[Proposal, ...],
        asker: str | None,
    ) -> Admitted | Refusal:
        if isinstance(proposal, Revise) and (base := rows.get(proposal.base)) is not None:
            proposal = keep_condition(proposal, base)
        data = fields(proposal)
        if isinstance(data, CreateIntention):
            if elsewhere := names_another_chat(data, context):
                return elsewhere
            for field in ("condition", "drop_when"):
                condition = getattr(data, field)
                if condition is not None and condition.form == "identity_event":
                    event = await self._event_room(condition.value, context.unit, asker)
                    if event is None:
                        return Refusal("unresolved_room", f"{field}.value.room")
                    data = replace(data, **{field: replace(condition, value=event)})
            trigger = data.trigger
            if isinstance(trigger, Mapping) and trigger.get("form") == "identity_event":
                event = await self._event_room(trigger.get("value"), context.unit, asker)
                if event is None:
                    return Refusal("unresolved_room", "trigger.value.room")
                trigger = {**trigger, "value": event}
                data = replace(data, trigger=trigger)
            proposal = replace(proposal, replacement=data) if isinstance(proposal, Revise) else data
        if not isinstance(proposal, CreateIntention) or not proposal.rooms:
            choice = decide_admission(
                proposal, context, shown, rows, refs, watch_kinds=self._watch_kinds, topics=topics,
            )
            if isinstance(choice, Refusal) or choice.row.delivery_mode != "choose_moment":
                return choice
            data = fields(proposal)
            prior = choice.base.origin_room if choice.base is not None else context.room
            if data.scope.origin_room is not None:
                destination = refs.rooms[data.scope.origin_room]
                if choice.base is not None and not data.citations and (
                    destination is None or destination.id != prior
                ):
                    return Refusal("scope_widening", "origin_room")
            else:
                destination = await self._identity.room(prior, context.unit) if prior else None
            if destination is None or destination.unit != context.unit:
                return Refusal("unresolved_room", "origin_room")
            return (unasked_in_private(data, choice.base, context, destination.id)
                    or await self._check_destination(choice, destination, "origin_room"))
        choices: list[Admitted] = []
        destinations: set[str] = set()
        for index, room in enumerate(proposal.rooms):
            graph_id = proposal.id if index == 0 else f"intention:{uuid4().hex}"
            part = _in_room(proposal, room, graph_id)
            choice = decide_admission(
                part, context, shown, rows, refs, watch_kinds=self._watch_kinds, topics=topics,
            )
            if isinstance(choice, Refusal):
                return choice
            destination = refs.rooms[room]
            if destination is None or destination.unit != context.unit:
                return Refusal("unresolved_room", "rooms")
            checked = (unasked_in_private(data, choice.base, context, destination.id)
                       or await self._check_destination(choice, destination, "rooms"))
            if isinstance(checked, Refusal):
                return checked
            if destination.id in destinations:
                return Refusal("invalid_field", "rooms")
            destinations.add(destination.id)
            choices.append(choice)
        return replace(choices[0], deliveries=tuple(choices[1:]))

    async def _check_destination(
        self, choice: Admitted, destination: RoomReference, field: str,
    ) -> Admitted | Refusal:
        if destination.id != choice.row.origin_room or not await self._identity.delivery_permits(
            choice.row, destination,
        ):
            return Refusal("scope_widening", field)
        if location_trigger(choice.row.trigger) and not destination.location:
            return Refusal("scope_widening", "trigger.value.family")
        # Items are recorded under a canonical identity: a nickname would never match.
        about = trigger_identity(choice.row.trigger)
        if about is not None and await self._identity.identity(about) != about:
            return Refusal("unresolved_identity", "trigger.value.about")
        return await self._unmatched(choice.row, about) or choice

    async def _unmatched(self, row: RowFacts, about: str | None) -> Refusal | None:
        """A trigger on anything but a current row's graph ID or a recorded source never fires."""
        places, entity = trigger_places(row.trigger), trigger_entity(row.trigger)
        ids = frozenset((*places, *((entity,) if entity is not None else ())))
        found = await self._store.read(row.unit, ids) if ids else {}
        for place in places:
            held = found.get(place)
            if (held is None or held.table != "presence_derived_places" or held.state != "live"
                    or not held.current or about not in held.identities):
                return Refusal("unresolved_match", "trigger.value.where")
        if entity is not None and (
            (held := found.get(entity)) is None or held.kind != "entity"
            or held.state != "admitted"
        ):
            return Refusal("unresolved_match", "trigger.value.about")
        condition = decode_condition_trigger(row.trigger)
        if isinstance(condition, ItemMatch) and (
            (condition.family == "social" and await self._identity.social_off(condition.about))
            or not await self._store.recorded(row.unit, row.id, condition)
        ):
            return Refusal("unrecorded_match", "trigger.value.family")
        return None

    async def _close(
        self, proposal: CloseIntention, context: PassContext, shown: set[str],
    ) -> Stored | Refusal | Unavailable:
        if proposal.witness not in shown:
            return Refusal("citation_not_shown", "closing_evidence")
        if proposal.id not in shown:
            return Refusal("stale_base", "base")
        try:
            if context.occasion == "wake" or context.portal_room is not None:
                row = (await self._store.read(
                    context.unit, frozenset({proposal.id}))).get(proposal.id)
                if row is not None and from_elsewhere(row, context) and (
                    refusal := await self._not_theirs_to_ask(row, context)
                ):
                    return refusal
                if context.occasion == "wake" and (
                    refusal := await self._wake_room(row, {})
                ):
                    return refusal
            return await self._store.writes.write(WriteContext.of_pass(context, shown), proposal)
        except AdmissionUnavailableError as exc:
            return Unavailable(proposal.id, exc.commit_uncertain)

    async def _answer_deed(
        self, proposal: AnswerDeed, context: PassContext, shown: set[str],
    ) -> Stored | Refusal | Unavailable:
        if proposal.deed_id not in shown:
            return Refusal("citation_not_shown", "deed")
        for ref in proposal.written:
            if ref not in shown:
                return Refusal("citation_not_shown", "written")
        try:
            # An answer names what this wake wrote or revised, never a row it was only shown.
            for ref in proposal.written:
                if ref == proposal.deed_id or not await self._store.confirmed(context, ref, None):
                    return Refusal("not_written_here", "written")
            rows = await self._store.read(context.unit, frozenset({proposal.deed_id}))
            deed = rows.get(proposal.deed_id)
            if deed is None or deed.table != "graph_deed" or deed.state != "live":
                return Refusal("invalid_field", "deed")
            if deed.deed_revision is not None and proposal.revision > deed.deed_revision:
                return Refusal("invalid_field", "revision")
            return await self._store.writes.write(WriteContext.of_pass(context, shown), proposal)
        except AdmissionUnavailableError as exc:
            return Unavailable(proposal.id, exc.commit_uncertain)

    async def _not_theirs_to_ask(self, row: RowFacts, context: PassContext) -> Refusal | None:
        """Only a request by a group room's speaker changes that room's matter from a portal."""
        portal, room = context.portal_room, row.origin_room
        if (context.occasion != "called" or row.kind != "intention" or portal is None
                or room is None or row.room_is_dm):
            return Refusal("scope_widening", "base")
        platform, room_id = split_room(room)
        if platform is not None and await self._identity.may_speak(
                platform, room_id, split_room(portal)[1]):
            return None
        return Refusal("not_a_speaker", "base")

    async def _wake_rooms(
        self, choice: Admitted, rows: Mapping[str, RowFacts], busy: dict[str, bool],
    ) -> Refusal | None:
        """The first refusal of a row the wake would write or link from."""
        for entry in (choice, *choice.topics, *choice.deliveries):
            sources = (rows.get(x.source) for x in entry.links if x.source != entry.row.id)
            for row in (entry.row, *sources):
                if refusal := await self._wake_room(row, busy):
                    return refusal
        return None

    async def _wake_room(self, row: RowFacts | None, busy: dict[str, bool]) -> Refusal | None:
        """Refuse a wake write to a held room's intention, reading each room's slot once."""
        if row is None or row.kind != "intention" or row.origin_room is None:
            return None
        room = self._room_slots.resolve(row.origin_room, row.unit)
        if room is None:
            return Refusal("unresolved_room", "origin_room")
        if room not in busy:
            busy[room] = await self._room_slots.held(room)
        if busy[room]:
            return Refusal("room_busy", "origin_room")
        return None

    def _protect(self, proposal: Proposal) -> Refusal | None:
        for field, text in _text(proposal):
            if scan_identifiers(text, content_checks=False):
                return Refusal("credential", field)
            if self._leak_guard.check(text):
                return Refusal("doctrine", field)
            if self._content_checks and scan_reply(text, content_checks=True):
                return Refusal("content", field)
        return None


def _principals(data: ProposalFields) -> tuple[str, ...]:
    if isinstance(data, CreateClaim):
        return tuple(name for name in (data.owed_by, data.owed_to) if name is not None)
    if not isinstance(data, CreateIntention):
        return ()
    said = data.event.event if data.event is not None else None
    asked_by = said.created_by if said is not None else None
    return (data.owner, data.owed_to, *((asked_by,) if asked_by is not None else ()))


def _unfit_request(
    data: ProposalFields, rows: Mapping[str, RowFacts], context: PassContext, base: RowFacts,
) -> Refusal | None:
    """The change cites its request and repeats nothing else its room may not hear."""
    asked = rows.get(context.asked or "")
    if asked is None or asked.id not in data.citations:
        return Refusal("missing_evidence", "citations")
    theirs = "\n".join(filter(None, (asked.words, context.answered, base.words)))
    said = {name: getattr(data, name, None)
            for name in ("content", "condition", "drop_when", "trigger", "event")}
    for field, text in (pair for name, value in said.items() for pair in _text(value, name)):
        if kept_in_portal(text, but=theirs):
            return Refusal("private_words", field)
    return None


def _in_room(proposal: CreateIntention, room: str, graph_id: str) -> CreateIntention:
    links = tuple(replace(
        link,
        source=graph_id if link.source == proposal.id else link.source,
        target=graph_id if link.target == proposal.id else link.target,
    ) for link in proposal.links)
    return replace(
        proposal, id=graph_id, links=links, rooms=(),
        scope=replace(proposal.scope, origin_room=room),
    )


def _unsafe_page(ref: SourceReference | None) -> bool:
    if ref is None or ref.kind != "page":
        return False
    decoded = unquote(ref.value)
    return scan_identifiers(decoded) is not None or looks_like_coordinate(decoded)


def _text(value: object, field: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(value, str):
        yield field, value
    elif is_dataclass(value) and not isinstance(value, type):
        for entry in data_fields(value):
            if entry.name != "provenance":
                name = f"{field}.{entry.name}" if field else entry.name
                yield from _text(getattr(value, entry.name), name)
    elif isinstance(value, Mapping):
        for key, inner in value.items():
            yield from _text(key, field)
            if isinstance(key, str) and type(inner) in (int, float):
                yield field, f"{key}: {inner}"
            yield from _text(inner, field)
    elif isinstance(value, (tuple, list)):
        if len(value) == 2 and all(type(x) in (int, float) for x in value):
            yield field, f"{value[0]}, {value[1]}"
        for inner in value:
            yield from _text(inner, field)


def _narrowed(row: RowFacts, told: Iterable[RowFacts]) -> RowFacts:
    for text in told:
        row = replace(
            row, exposure=max(row.exposure, text.exposure, key=ExposureOrder.index),
            lineage=row.lineage.union(row_lineage(text, unit_pass=True)),
            origin_room=row.origin_room if text.origin_room in {None, row.origin_room} else None)
    return row
