"""Build a pass's context from its floor and one scoped graph retrieval."""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from time import monotonic

from nora.domain.blocks import ContextBlock, engagement_order
from nora.domain.graph_registration import may_disclose
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import RoomFacts
from nora.memory.adapters.pass_anchors import AnchorRead, SqlPassAnchors
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks, ProfileRead
from nora.memory.adapters.review_blocks import review_block
from nora.memory.adapters.wake_blocks import wake_blocks
from nora.memory.adapters.wake_questions import SqlWakeQuestions
from nora.memory.app.act_scope import active_act_authority, seed_pass_rooms
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.graph import PointerKind
from nora.memory.domain.pass_declarations import PassDeclaration, PassName, declaration
from nora.memory.domain.pass_inputs import (
    AssembledPass,
    PassInput,
    PassScope,
    ProactiveInput,
    ReviewInput,
    WakeInput,
    pass_query,
)
from nora.memory.domain.presentations import EntityAnchor, lessons, profile, related
from nora.memory.domain.retrieval import (
    ACCESS_UNREAD,
    RETRIEVAL_TIMEOUT_SECONDS,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalResult,
    RetrievalUnavailableError,
    edge_cause,
)
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate, span


class PassAssembler:
    def __init__(
        self, anchors: SqlPassAnchors, retrieval: RetrievalService,
        *, metrics: Metrics | None = None, questions: SqlWakeQuestions | None = None,
    ) -> None:
        self._questions = questions
        self._anchors = anchors
        self._retrieval = retrieval
        self._metrics = metrics

    async def read_profiles(
        self, room: ReadingRoom, subjects: Mapping[tuple[PointerKind, str], str],
        now: datetime, *, concerns: frozenset[str] = frozenset(),
        as_of: datetime | None = None, timeout_seconds: float = 12,
        audience_rooms: Sequence[ReadingRoom] = (),
    ) -> dict[tuple[PointerKind, str], ProfileRead]:
        """Read bounded profiles for explicit subjects from the turn's room."""
        authority = active_act_authority()
        context = authority.pass_context if authority is not None else None
        clock = context.ceiling if context is not None else None
        if clock is not None:
            as_of = None
        bounds = declaration("called").bounds(as_of or now, clock=clock)
        facts = RoomFacts(room.platform, frozenset(), "", None)
        dm_rooms: frozenset[str] = frozenset()
        anchors = {key: EntityAnchor("", key[1], key[0]) for key in subjects}
        try:
            async with asyncio.timeout(timeout_seconds), self._anchors.request_snapshot():
                facts, dm_rooms, anchors = await self._anchors.profile_subjects(
                    room, tuple(subjects), concerns=concerns, as_of=as_of, ceiling=clock,
                )
                if context is not None and (
                    facts.unit != context.unit
                    or (context.room is not None and not facts.is_room(context.room))
                ):
                    raise RetrievalUnavailableError("reading_room_unavailable")
                ids = tuple(a.graph_id for a in anchors.values() if a.graph_id)
                result = await self._retrieval.read_claims(
                    room, ids, bounds, concerns=concerns, as_of=as_of, now=clock or now,
                )
                for other in audience_rooms:
                    check = await self._retrieval.read_claims(
                        other, ids, bounds,
                        concerns=concerns, as_of=as_of, now=clock or now,
                    )
                    check = check.of_share("profiles")
                    if check.status == "unavailable":
                        raise RetrievalUnavailableError(check.cause or "reading_room_unavailable")
                    permitted = {row.graph_id for row in check.rows}
                    result = replace(result, rows=tuple(
                        row for row in result.rows if row.graph_id in permitted
                    ))
                    if result.status != "unavailable" and check.status == "partial":
                        result = replace(
                            result, status="partial",
                            limits=tuple(dict.fromkeys((*result.limits, *check.limits))),
                        )
        except (RetrievalUnavailableError, TimeoutError) as exc:
            cause = "graph_read_timeout" if isinstance(exc, TimeoutError) else str(exc)
            result = RetrievalResult("unavailable", bounds, cause=cause)
        if authority is None:
            location = facts.location if not audience_rooms else None
            result = replace(result, rows=tuple(
                row for row in result.rows if may_disclose(row.exposure, location)
            ))
        renderer = GraphPresentationBlocks(
            clock or as_of or now, facts, dm_rooms,
        )
        return {
            key: ProfileRead(anchor, profile(
                result.of_share("profiles"), anchor,
                {anchor.pointer_ref: subjects[key]} if anchor.pointer_ref else {},
            ), renderer)
            for key, anchor in anchors.items()
        }

    async def still_visible(
        self, ids: Iterable[str], scope: PassScope, now: datetime,
    ) -> bool:
        """Whether the room of `scope` may be shown each of these rows, or nobody may any more."""
        return await self._anchors.still_visible(tuple(sorted(ids)), scope.unit, scope.room, now)

    async def assemble(
        self, pass_name: PassName, data: PassInput, floor: Sequence[ContextBlock],
        scope: PassScope, now: datetime,
    ) -> AssembledPass:
        started = monotonic()
        with span("cognition.assemble", **{"nora.pass_name": pass_name}):
            assembled = await self._assemble(pass_name, data, floor, scope, now)
            annotate(**{
                "nora.outcome": assembled.status,
                "nora.cognition.blocks": len(assembled.blocks),
            })
            if self._metrics is not None:
                self._metrics.inc(
                    "nora_cognition_assembly_total",
                    pass_name=pass_name, status=assembled.status,
                )
                self._metrics.observe(
                    "nora_cognition_assembly_seconds",
                    monotonic() - started, pass_name=pass_name,
                )
            return assembled

    async def _assemble(
        self, pass_name: PassName, data: PassInput, floor: Sequence[ContextBlock],
        scope: PassScope, now: datetime,
    ) -> AssembledPass:
        choice = declaration(pass_name)
        authority = active_act_authority()
        context = authority.pass_context if authority is not None else None
        clock = context.ceiling if context is not None else None
        if clock is not None:
            scope = replace(scope, as_of=None)
        bounds = choice.bounds(scope.as_of or now, clock=clock, data=data)
        seeds, result, claims, records = await self._read_pass(
            choice, data, scope, bounds, now, clock)
        if seeds.partial is not None and result.status != "unavailable":
            result = replace(result, status="partial", cause=result.cause or seeds.partial)
        if isinstance(data, WakeInput) and result.status != "unavailable":
            seed_pass_rooms(seeds.room_entities)
        builder = GraphPresentationBlocks(now, seeds.room, seeds.dm_rooms)
        due_ids: frozenset[str] = frozenset()
        agenda_stimuli: tuple[GraphStimulus, ...] = ()
        unreadable: tuple[GraphStimulus, ...] = ()
        review_due: tuple[tuple[str, datetime], ...] = ()
        if isinstance(data, ProactiveInput) and data.intention is not None:
            due, due_ids = builder.due_intention(
                result, data.intention, data.eligible_at, data.witness,
            )
            floor = (*floor, due)
        elif isinstance(data, WakeInput):
            agenda, due_ids, agenda_stimuli, unreadable = wake_blocks(
                data, result, builder, seeds.wake_anchors, seeds.stimulus_heads, seeds.unreadable,
            )
            matters = builder.matters_block(seeds.matters, read=seeds.cause is None)
            floor = (*agenda, matters, *floor)
            if self._questions:
                floor = (builder.entities_block(result.entities), *floor)
                due_ids |= {row.graph_id for row, _ in result.entities or ()}
        elif isinstance(data, ReviewInput) and seeds.review_due:
            docket, due_ids, review_due = review_block(
                result, builder, seeds.review_due, seeds.review_evidence,
            )
            floor = (docket, *floor)
        blocks, shown = _presentation_order(
            choice, seeds, result, floor, now, claims=claims,
            floor_ids=due_ids,
            due_id=data.intention if isinstance(data, ProactiveInput) else None,
            show_nora_profile=scope.show_nora_profile, records=records,
        )
        observed: tuple[tuple[str, str], ...] = ()
        if clock is not None and isinstance(data, WakeInput):
            digests = {row.graph_id: row.input_digest for row in result.rows}
            observed = tuple(
                (id_, digest) for id_ in (stimulus.graph_id for stimulus in agenda_stimuli)
                if (digest := digests.get(seeds.stimulus_heads.get(id_, id_)))
            )
        return AssembledPass(
            blocks, result.status, result.cause, shown,
            not isinstance(data, ProactiveInput) or data.event is not None
            or (data.intention in due_ids
                and (data.witness is None or data.witness.graph_id in due_ids)), observed,
            agenda_stimuli, unreadable, review_due, seeds.review_next, seeds.witness_gone,
            seeds.unknown_members
            or (result.status == "unavailable" and result.cause in ACCESS_UNREAD),
        )

    async def _read_pass(
        self, choice: PassDeclaration, data: PassInput, scope: PassScope,
        bounds: RetrievalBounds, now: datetime, clock: datetime | None,
    ) -> tuple[AnchorRead, RetrievalResult, RetrievalResult, RetrievalResult]:
        started = asyncio.get_running_loop().time()
        deadline = started + RETRIEVAL_TIMEOUT_SECONDS
        if scope.read_deadline is not None:
            deadline = min(scope.read_deadline, deadline)
        # Anchors, lexical search and embedding share the first half of the remaining budget.
        # Preserve the latter half for the walk and load when the embedder stalls.
        embedding_deadline = started + (deadline - started) / 2
        query = "" if choice.since_yesterday else pass_query(data)
        try:
            if scope.anchor_failure is not None:
                raise RetrievalUnavailableError(scope.anchor_failure)
            async with (
                self._retrieval.asking(query, embedding_deadline) as asked,
                self._anchors.request_snapshot(),
            ):
                seeds = await self._anchors.build(choice, data, scope, now, ceiling=clock)
                if seeds.required_since is not None:
                    bounds = replace(bounds, since=min(bounds.since, seeds.required_since))
                if seeds.cause is not None:
                    failure = RetrievalResult("unavailable", bounds, cause=seeds.cause)
                    return seeds, failure, failure, failure
                ids = tuple(dict.fromkeys(
                    key for key in (
                        *(subject.graph_id for subject in (*seeds.collective, *seeds.people)
                          if scope.show_nora_profile or "lessons" in choice.presentations
                          or subject.pointer_ref != "nora"),
                        *seeds.room_entities,
                    ) if key
                ))
                result = await self._retrieval.retrieve(
                    scope.room, _render_anchors(choice, data, seeds), bounds,
                    concerns=scope.concerns if clock is not None else seeds.concerns,
                    as_of=scope.as_of, now=now, asked=asked, follows_links=choice.follows_links,
                    claim_subjects=(
                        ids if set(choice.presentations) & {
                            "profile", "lessons", "intentions_and_situations",
                        }
                        else ()
                    ),
                )
                claims = result.claims or result
        except RetrievalUnavailableError as exc:
            failed_scope = replace(scope, anchor_failure=str(exc))
            seeds = await self._anchors.build(choice, data, failed_scope, now, ceiling=clock)
            result = RetrievalResult("unavailable", bounds, cause=str(exc))
            claims = result
        if isinstance(data, WakeInput) and self._questions and result.status != "unavailable":
            heads, at = seeds.stimulus_heads, asyncio.get_running_loop().time()
            result = await self._questions.add_to(
                result, tuple(dict.fromkeys(
                    heads.get(key, key) for s in data.stimuli for key in (s.graph_id, *s.item_refs)
                )), scope.room, scope.concerns if clock is not None else seeds.concerns,
                scope.as_of, now, until=at + (deadline - at) / 2)
        records = result
        # A read of its own, after the pass's: one that is stopped cannot take the others with it.
        if choice.since_yesterday and result.status != "unavailable":
            records = await self._since_yesterday(scope, seeds, bounds, now, deadline)
        return seeds, result, claims, records

    async def _since_yesterday(
        self, scope: PassScope, seeds: AnchorRead, bounds: RetrievalBounds, now: datetime,
        deadline: float,
    ) -> RetrievalResult:
        """What whoever is here may know of what is remembered since yesterday began."""
        today = bounds.until.astimezone(now.tzinfo).replace(
            hour=0, minute=0, second=0, microsecond=0)
        # At most half of what is left, so that a slow read costs the pass its records alone.
        left = deadline - asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(max(0.0, left / 2)):
                return await self._retrieval.search(
                    scope.room, RetrievalAnchors(by_time=True),
                    replace(bounds, since=today - timedelta(days=1)), concerns=seeds.concerns,
                    as_of=scope.as_of, already_shown=frozenset(), now=now,
                )
        except TimeoutError:
            return RetrievalResult("unavailable", bounds, cause="graph_read_timeout")


def _render_anchors(
    choice: PassDeclaration, data: PassInput, seeds: AnchorRead,
) -> RetrievalAnchors:
    anchors = replace(seeds.anchors, include_settled=(
        "intentions_and_situations" in choice.presentations
    ))
    if choice.since_yesterday:
        anchors = replace(anchors, query="")
    if "lessons" in choice.presentations and (nora := seeds.collective[0].graph_id):
        anchors = replace(anchors, graph_ids=(*anchors.graph_ids, nora))
    if (
        isinstance(data, ProactiveInput)
        and data.event is not None
        and (unit := seeds.collective[-1].graph_id)
    ):
        anchors = replace(anchors, graph_ids=(*anchors.graph_ids, unit))
    return anchors


def _presentation_order(
    choice: PassDeclaration, seeds: AnchorRead, result: RetrievalResult,
    floor: Sequence[ContextBlock], now: datetime, *, claims: RetrievalResult,
    floor_ids: frozenset[str] = frozenset(), show_nora_profile: bool = True,
    due_id: str | None = None, records: RetrievalResult | None = None,
) -> tuple[tuple[ContextBlock, ...], frozenset[str]]:
    builder = GraphPresentationBlocks(now, seeds.room, seeds.dm_rooms)
    early: list[ContextBlock] = []
    late: list[ContextBlock] = []
    shown: set[str] = set(floor_ids)
    hidden: set[str] = set()
    engagement = choice.input_type not in (WakeInput, ReviewInput)
    chosen = choice.presentations
    if "lessons" in chosen:
        with_skills = choice.input_type is WakeInput
        rows, read = lessons(claims, skills=with_skills), claims.of_share("lessons")
        early.append(builder.lessons_block(read.of_share("skills") if with_skills else read, rows))
        shown.update(row.graph_id for row in rows)
    if "profile" in chosen:
        subjects = (*seeds.collective, *seeds.people)
        if not show_nora_profile:
            nora = tuple(subject for subject in subjects if subject.pointer_ref == "nora")
            hidden.update(builder.profiles_block(claims, nora, seeds.names)[1])
            subjects = tuple(subject for subject in subjects if subject not in nora)
        block, ids = builder.profiles_block(claims.of_share("profiles"), subjects, seeds.names)
        early.append(block)
        shown.update(ids)
        if claims.status != "unavailable":
            shown.update(subject.graph_id for subject in subjects if subject.graph_id)
    if "intentions_and_situations" in chosen:
        standing = replace(result, rows=(
            *(row for row in result.rows if row.kind != "claim" and row.graph_id != due_id),
            *(row for row in claims.rows if row.kind == "claim"),
        ))
        if seeds.whole_unit and result.status != "unavailable":
            # A wake reads its intentions apart from the walk: the walk's own limits say
            # nothing about them, only whether that read was cut or a row did not come back.
            shown_ids = {row.graph_id for row in result.rows}
            cut = seeds.standing_cut or any(id_ not in shown_ids for id_ in seeds.standing)
            cause = "standing_limit" if cut else edge_cause(standing.rows)
            standing = replace(standing, status="partial" if cause else "ok", limits=(),
                               cause=cause)
        situations = claims.of_share("situations")
        if situations.status in ("partial", "unavailable") and result.status != "unavailable":
            standing = replace(standing, status=situations.status, cause=situations.cause)
        block, ids = builder.standing_block(
            standing, seeds.room_ref, seeds.room_entities,
            whole_unit=seeds.whole_unit,
        )
        late.append(block)
        shown.update(ids)
    if "connected_records" in chosen:
        records = result if records is None else records
        rows = related(records, shown | hidden)
        previewed: set[str] = set()
        late.append(builder.related_block(
            records, rows, previewed=previewed if engagement else None,
        ))
        # A shortened exchange grants its own handle, never unseen references or witnesses.
        shown.update(row.graph_id for row in rows if row.graph_id in previewed
                     and row.unavailable is None)
        complete = tuple(row for row in rows if row.graph_id not in previewed)
        shown.update(key for row in complete for key in row.shown_ids())
        shown.update(
            cite.graph_id for row in complete if row.source == "graph_exchange"
            for cite in row.evidence if not cite.deleted_source
        )
    blocks = (*early, *floor, *late)
    if engagement:
        blocks = engagement_order(blocks)
    return blocks, frozenset(shown if result.status != "unavailable" else ())
