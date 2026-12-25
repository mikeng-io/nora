"""Serialize admitted proposals to the shared graph store."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.doctrine_check import LawRule
from nora.domain.graph_registration import Exposure, InputScope, inherited_scope
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import Lineage
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    INTENTION,
    NORA_PASS_OUTPUT,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import (
    AdmissionTopic,
    GraphWriteError,
    RowData,
    SqlCognitiveGraph,
    dependent_claims,
    visible_to_reads,
)
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import item_graph_id
from nora.memory.adapters.admission_rows import GRAPH_TABLES, SqlAdmissionRows
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.adapters.condition_sources import ConditionSources
from nora.memory.adapters.delivery_arbitration import (
    DeliveryReadError,
    check_deliveries,
    lock_deliveries,
)
from nora.memory.adapters.graph_clock import carry_on, nudge_first_due, publish_carried
from nora.memory.adapters.lesson_tally import rebuild_lesson_tally
from nora.memory.adapters.matters import matters_like
from nora.memory.adapters.offer_holder import waits_on_offer
from nora.memory.adapters.review_grades import check_grade
from nora.memory.adapters.sightings import hold_nameable
from nora.memory.adapters.skill_reads import skill_deeds, skill_inventory
from nora.memory.app.condition_matcher import ConditionMatcher
from nora.memory.domain.admission import Admitted, Refusal, RefusalReason, fields
from nora.memory.domain.admission_ports import (
    AdmissionUnavailableError,
    AdmissionWriteRefusedError,
    LessonChecker,
    NewMatter,
    Stored,
)
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    Link,
    PassContext,
    Proposal,
    Retire,
    Revise,
    RowFacts,
)
from nora.memory.domain.conditions import ItemMatch
from nora.memory.domain.lesson_admission import LessonInventory, lesson_inventory_refusal
from nora.memory.domain.operator_changes import DATED_PART, HANGS_BY
from nora.memory.domain.sightings import SIGHTING_PART, SightingConsent, is_sighting
from nora.memory.domain.skill_admission import (
    LEARNED_PARTS,
    SKILL_PART,
    DeedRecord,
    SkillInventory,
    SkillRules,
    skill_content,
    skill_inventory_refusal,
)
from nora.memory.domain.time_trigger import (
    Continuation,
    missed_field,
    repeats,
    starts_anew,
)

_stamp = PassContext.stamp


class SqlAdmissionStore:
    def __init__(
        self, rows: SqlAdmissionRows, graph: SqlCognitiveGraph, engine: AsyncEngine,
        *, lesson_checker: LessonChecker | None = None, support: SqlClaimSupport | None = None,
        consent: SightingConsent | None = None,
    ) -> None:
        self._rows = rows
        self._graph = graph
        self._engine = engine
        self._lesson_checker = lesson_checker
        self._consent = consent
        self._support = support or SqlClaimSupport(engine, graph)
        self._matcher = ConditionMatcher()

    async def read(self, unit: str, ids: frozenset[str]) -> Mapping[str, RowFacts]:
        return await self._rows.read(unit, ids)

    async def matters_like(
        self, unit: str, at: datetime | None, matter: NewMatter,
    ) -> Mapping[str, RowFacts]:
        try:
            async with self._engine.connect() as conn:
                ids = await matters_like(conn, unit, at, matter)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        rows = await self.read(unit, frozenset(ids))
        return {id_: rows[id_] for id_ in ids if id_ in rows}

    async def waits_on_offer(self, unit: str, intention: str) -> bool:
        try:
            async with self._engine.connect() as conn:
                return await waits_on_offer(conn, unit, intention)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def lesson_inventory(self, unit: str) -> LessonInventory:
        clock = self._engine.get_execution_options().get("semantic_clock")
        try:
            async with self._engine.connect() as conn:
                return await _lesson_inventory(conn, unit, clock() if clock is not None else None)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def skill_inventory(self, unit: str) -> SkillInventory:
        clock = self._engine.get_execution_options().get("semantic_clock")
        try:
            async with self._engine.connect() as conn:
                return await skill_inventory(conn, unit, clock() if clock is not None else None)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def skill_deeds(
        self, unit: str, ids: tuple[str, ...], at: datetime | None,
    ) -> Mapping[str, DeedRecord]:
        clock = self._engine.get_execution_options().get("semantic_clock")
        now = at or (clock() if clock is not None else datetime.now(UTC))
        try:
            async with self._engine.connect() as conn:
                return await skill_deeds(conn, unit, ids, now)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def check_grade(self, unit: str, proposal: CreateClaim) -> None:
        """Raise what the write would refuse this grade for. It keeps no lock or write."""
        try:
            async with self._engine.connect() as conn:
                await check_grade(conn, unit=unit, proposal=proposal)
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def recorded(self, unit: str, intention: str, condition: ItemMatch) -> bool:
        """Whether any source records what this item match waits for, as the matcher reads it."""
        try:
            async with self._engine.connect() as conn:
                return bool(await ConditionSources(conn).items(
                    {"unit": unit, "id": intention}, condition))
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def confirmed(
        self, context: PassContext, graph_id: str, witness: str | None,
    ) -> bool:
        # A close updates an existing intention. Only its named witness proves the effect.
        match: sa.Select | sa.CompoundSelect
        if witness is not None:
            match = sa.select(EDGE.c.id).where(
                EDGE.c.unit == context.unit, EDGE.c.src_id == graph_id,
                EDGE.c.dst_id == witness, EDGE.c.type == "closed_by", EDGE.c.state == "live",
            )
        else:
            match = sa.union_all(*(
                sa.select(table.c.id).where(
                    table.c.unit == context.unit, table.c.id == graph_id,
                    table.c["pass"] == context.pass_id, table.c.occasion == context.occasion,
                ) for table in GRAPH_TABLES.values()
            ))
        try:
            async with self._engine.connect() as conn:
                return await conn.scalar(match) is not None
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=True) from exc

    async def close(
        self, intention: str, witness: str, context: PassContext,
    ) -> Stored | Refusal:
        committing = False
        try:
            async with self._engine.begin() as conn:
                batch = SqlIntentionBatch(conn, self._graph, pass_id=context.pass_id)
                row = await batch.one(context.unit, intention)
                if row is None:
                    return Refusal("stale_base", "base")
                refusal = await self._matcher.close(batch, row, witness)
                if refusal is not None:
                    return refusal
                committing = True
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=committing) from exc
        return Stored(intention)

    async def answer_deed(
        self, deed_id: str, revision: int, written: tuple[str, ...],
        dismissal_reason: str | None, context: PassContext,
    ) -> Stored | Refusal:
        row_id = item_graph_id(
            NORA_PASS_OUTPUT.name,
            (context.unit, context.pass_id, "deed_answer", deed_id, revision),
            context.unit,
        )
        from nora.memory.adapters.wake_claims import owed_deed_revisions  # wake_claims imports this

        at = _write_clock(self._engine, context) or datetime.now(UTC)
        committing = False
        try:
            async with self._engine.begin() as conn:
                owed = {
                    required for _key, required
                    in await owed_deed_revisions(conn, context.unit, context.pass_id, deed_id)
                }
                covers = sorted(required for required in owed if required <= revision)
                if not covers:
                    # Only a wake that claimed the deed was shown what it owes.
                    return (Refusal("invalid_field", "revision") if owed
                            else Refusal("no_answer_due", "deed"))
                payload = {
                    "deed_id": deed_id,
                    "revision": revision,
                    "covers": covers,
                    "written": list(written),
                    "dismissal_reason": dismissal_reason,
                }
                await conn.execute(
                    pg_insert(REGISTRY).values(
                        id=row_id, unit=context.unit, kind="item",
                        table_name=NORA_PASS_OUTPUT.name, occurred_at=at,
                    ).on_conflict_do_nothing(index_elements=[REGISTRY.c.id, REGISTRY.c.unit]),
                )
                await conn.execute(
                    pg_insert(NORA_PASS_OUTPUT).values(
                        id=row_id, graph_id=row_id, unit=context.unit,
                        kind="item", basis="observed", state="live",
                        exposure="internal", origin_room=context.room,
                        identities=[], lineage={}, occurred_at=at, asserted_at=at,
                        output_kind="deed_answer", content=payload,
                        **_stamp(context),
                    ).on_conflict_do_nothing(index_elements=[NORA_PASS_OUTPUT.c.id]),
                )
                committing = True
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=committing) from exc
        return Stored(row_id)

    def _current_lesson_law(self, checked_law: tuple[LawRule, ...] | None) -> tuple[LawRule, ...]:
        refusal = Refusal("check_unavailable", "content")
        if self._lesson_checker is None or checked_law is None:
            raise AdmissionWriteRefusedError(refusal)
        try:
            current = self._lesson_checker.rules()
        except Exception as exc:
            raise AdmissionWriteRefusedError(refusal) from exc
        # ponytail: the unit lock covers the compare but permits doctrine reloads before commit.
        if current != checked_law:
            raise AdmissionWriteRefusedError(refusal)
        return checked_law

    async def _learned_budget(
        self, conn: AsyncConnection, data: CreateClaim, decision: Admitted, context: PassContext,
        semantic_at: datetime | None, checked_law: tuple[LawRule, ...] | None,
        rules: SkillRules | None,
    ) -> None:
        """Re-check a lesson's or skill's unit budget under the unit lock a racing write takes."""
        reason: str | None
        if data.part == SKILL_PART:
            self._current_lesson_law(checked_law)
            skill = skill_content(data.content)
            if skill is None or rules is None:
                raise AdmissionWriteRefusedError(Refusal("check_unavailable", "content"))
            inventory = await skill_inventory(conn, context.unit, semantic_at)
            reason = skill_inventory_refusal(
                skill, inventory, rules, decision.held_lesson, decision.lesson_evidence_at,
            )
        elif isinstance(data.content, str):
            law = self._current_lesson_law(checked_law) if data.part == "lesson" else ()
            reason = lesson_inventory_refusal(
                data.content, await _lesson_inventory(conn, context.unit, semantic_at), law,
                decision.held_lesson, decision.lesson_evidence_at,
            )
        else:
            return
        if reason is not None:
            raise AdmissionWriteRefusedError(Refusal(cast(RefusalReason, reason), "content"))

    async def persist_admitted_proposal(
        self, decision: Admitted, context: PassContext, stored: Stored,
        *, checked_law: tuple[LawRule, ...] | None = None,
        skill_rules: SkillRules | None = None, within: AsyncConnection | None = None,
    ) -> object:
        semantic_at = _write_clock(self._engine, context)
        now = semantic_at or datetime.now(UTC)
        _refuse_missed(decision, now)
        write_context = replace(context, clock=semantic_at) if semantic_at is not None else context
        row, edges = _serialize(decision, write_context)
        if semantic_at is not None and "ended_at" in row:
            row["ended_at"] = semantic_at
        topics = tuple(
            AdmissionTopic(*_serialize(topic, write_context),
                           topic.base.state if topic.base else None)
            for topic in decision.topics
        )
        base, survivor = decision.base, decision.survivor
        data = fields(decision.proposal)
        derive_about = isinstance(data, CreateIntention) or (
            isinstance(data, CreateClaim)
            and (context.occasion != "wake" or bool(data.scope.identities))
        )
        carried = _carried_links(decision.proposal)
        revisions = isinstance(decision.proposal, (Revise, Retire))
        scheduled = (
            decision.row.kind == "intention" and decision.row.state == "open"
            and decision.row.delivery_mode == "choose_moment"
        )
        is_lesson = isinstance(data, CreateClaim) and data.part in LEARNED_PARTS
        confirmed_by = data.confirmed_by if isinstance(data, Retire) else None
        cited_by = data.source if isinstance(data, AddEdge) and data.type == "cites" else None
        support_claim = cited_by or (stored.id if decision.row.kind == "claim" else None)
        grade_target: RowData | None = None
        series = scheduled and base is not None and repeats(base.trigger)
        carried_on: Continuation | None = None

        async def before_write(conn: AsyncConnection) -> None:
            nonlocal grade_target, carried_on
            if series and base is not None:
                carried_on = await _go_on(conn, row, base.trigger, now)
                return
            if cited_by:
                await lock_claim_unit(conn, context.unit)
                return
            if confirmed_by is not None:
                confirming = await conn.scalar(sa.select(CLAIM.c.id).where(
                    CLAIM.c.unit == context.unit, CLAIM.c.id == confirmed_by,
                    CLAIM.c.part == "trait", CLAIM.c.state == "live", visible_to_reads(CLAIM),
                ))
                if confirming is None:
                    raise AdmissionWriteRefusedError(Refusal("stale_base", "confirmed_by"))
                return
            if isinstance(data, CreateClaim) and data.part == "grade":
                grade_target = await check_grade(conn, unit=context.unit, proposal=data)
                row["asserted_at"] = semantic_at or sa.func.clock_timestamp()
                return
            await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(f"lesson:unit:{context.unit}", 0),
            )))
            if isinstance(data, CreateClaim):
                await self._learned_budget(
                    conn, data, decision, context, semantic_at, checked_law, skill_rules,
                )

        async def after_write(conn: AsyncConnection) -> None:
            nudge_first_due(conn, row)
            await publish_carried(conn, row, carried_on)
            if decision.deliveries:
                await _additional_deliveries(conn, decision.deliveries, write_context)
            for type_ in carried if base is not None else ():
                await _carry_inferred(conn, base.id, decision.row, write_context, type_)
            if derive_about:
                for part in (decision, *decision.deliveries):
                    await _computed_about(conn, part.row, write_context)
            if scheduled:
                await lock_deliveries(conn, context.unit)
                await check_deliveries(conn, context.unit, (stored.id, *stored.other_deliveries))
            if is_lesson:
                at = semantic_at or (await conn.execute(sa.select(sa.func.now()))).scalar_one()
                await rebuild_lesson_tally(
                    conn, self._graph, unit=context.unit, claim_id=stored.id, at=at,
                )
            if support_claim is not None:
                at = write_context.clock or (
                    await conn.execute(sa.select(sa.func.now()))
                ).scalar_one()
                await self._support.rebuild(
                    unit=context.unit, claim_id=support_claim, at=at, conn=conn,
                )
            if revisions:
                await _dependency(conn, stored, row, context, semantic_at)
            if isinstance(data, CreateClaim) and data.grade == "weakened" and grade_target:
                await _weakened(conn, stored, row, grade_target, semantic_at)

        try:
            await self._graph.write_admission(
                GRAPH_TABLES[decision.row.kind], row, edges,
                base_state=base.state if base is not None and survivor is None else None,
                retire=isinstance(decision.proposal, Retire),
                merge=(base.id, survivor.id) if base is not None and survivor is not None else None,
                topics=topics,
                before_lock=partial(
                    hold_nameable, unit=context.unit, claim=row, item=data.citations[0],
                    consent=self._consent, provenance=data.provenance,
                ) if is_sighting(data) and within is None else None,
                before_write=before_write if (
                    cited_by or is_lesson or context.occasion in ("operator", "review")
                    or confirmed_by is not None or series
                ) else None,
                after_write=after_write if (
                    derive_about or revisions or scheduled or support_claim is not None
                ) else None,
                within=within,
            )
        except GraphWriteError as exc:
            raise AdmissionUnavailableError(commit_uncertain=exc.commit_uncertain) from exc
        except DeliveryReadError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        return carried_on.trigger if carried_on is not None else None


async def _go_on(
    conn: AsyncConnection, row: RowData, held: object, now: datetime,
) -> Continuation:
    """Write into `row` where the series it revises goes on."""
    carried = await carry_on(conn, row, held, now)
    if carried is None:
        raise AdmissionWriteRefusedError(Refusal("series_over", "trigger"))
    row["trigger"] = carried.trigger
    return carried


async def _weakened(
    conn: AsyncConnection, stored: Stored, row: RowData, target: RowData,
    semantic_at: datetime | None,
) -> None:
    if row["exposure"] == "operator":
        return
    at = semantic_at or (await conn.execute(sa.select(sa.func.now()))).scalar_one()
    await SqlGraphStimuli.append_in(conn, GraphStimulus(
        row["unit"], "dependency", target["id"], at, "review",
        room=target["origin_room"], occurrence=stored.id,
    ))


async def _lesson_inventory(
    conn: AsyncConnection, unit: str, semantic_at: datetime | None,
) -> LessonInventory:
    c = CLAIM.c
    at = semantic_at or sa.func.now()
    content = sa.case((c.state == "live", c.content)).label("content")
    rows = (await conn.execute(sa.select(c.id, content, c.state, c.asserted_at).where(
        c.unit == unit, c.part == "lesson", sa.or_(
            sa.and_(c.state == "live", sa.or_(c.valid_to.is_(None), c.valid_to > at),
                    ~sa.func.nora_graph_revoked(c.unit, c.id)),
            sa.and_(c.state == "retired", c.writer == "operator", c.occasion == "operator"),
        ),
    ))).all()
    return LessonInventory(
        tuple((row.id, str(row.content)) for row in rows if row.state == "live"),
        tuple(row.asserted_at for row in rows if row.state == "retired"),
    )


async def _additional_deliveries(
    conn: AsyncConnection, decisions: tuple[Admitted, ...], context: PassContext,
) -> None:
    writes = [_serialize(decision, context) for decision in decisions]
    rows = [row for row, _ in writes]
    edges = [edge for _, links in writes for edge in links]
    await _register(conn, rows + edges)
    await conn.execute(sa.insert(INTENTION).values(rows))
    if edges:
        await conn.execute(sa.insert(EDGE), edges)


async def _register(conn: AsyncConnection, rows: list[dict[str, Any]]) -> None:
    await conn.execute(sa.insert(REGISTRY), [
        {**{name: row[name] for name in ("id", "unit", "kind")}, "table_name": row["kind"]}
        for row in rows
    ])


def _carried_links(proposal: Proposal) -> tuple[str, ...]:
    # What a revision is about, and the matter a situation hangs under, unless it names its own.
    if not isinstance(proposal, Revise):
        return ()
    data = proposal.replacement
    if not isinstance(data, (CreateClaim, CreateIntention)):
        return ()
    named = {link.type for link in data.links}
    hangs = isinstance(data, CreateClaim) and data.part == DATED_PART and HANGS_BY not in named
    about = not data.replace_about and "about" not in named
    return (*(("about",) if about else ()), *((HANGS_BY,) if hangs else ()))


async def _carry_inferred(
    conn: AsyncConnection, base: str, head: RowFacts, context: PassContext, type_: str,
) -> None:
    """Give a revision the inferred links of one type that the row it replaces had."""
    e = EDGE.c
    rows = await conn.execute(sa.select(EDGE).where(
        e.unit == head.unit, e.src_id == base, e.type == type_, e.state == "live",
        e.basis == "inferred",
    ).with_for_update(read=True))
    head_scope = InputScope(cast(Exposure, head.exposure), head.lineage)
    edges = []
    for old in rows.mappings():
        old_scope = InputScope(old["exposure"], Lineage.from_json(old["lineage"]))
        scope = inherited_scope(
            (head_scope, old_scope), build_lineage=Lineage(), minimum="external",
        )
        link = Link(
            type=type_, source=head.id, target=old["dst_id"], basis="inferred",
            reasoning=old["reasoning"], confidence=old["confidence"],
        )
        edges.append({
            **_stamp(context), **_link_values(link), "id": f"edge:{uuid4().hex}",
            "unit": head.unit, "origin_room": head.origin_room, "identities": list(head.identities),
            "exposure": scope.exposure,
            "lineage": scope.lineage.to_json(),
        })
    if edges:
        await _register(conn, edges)
        await conn.execute(sa.insert(EDGE), edges)


async def _computed_about(conn: AsyncConnection, row: RowFacts, context: PassContext) -> None:
    people = {identity for identity in row.identities if identity is not None}
    if not people:
        return
    entity = ENTITY.c
    query = sa.select(
        entity.id, entity.exposure, entity.lineage,
    ).where(
        entity.unit == row.unit, entity.pointer_kind == "identity",
        entity.pointer_ref.in_(people), entity.state == "admitted",
    ).ext(distinct_on(entity.pointer_ref)).order_by(entity.pointer_ref, entity.id)
    pointers = (await conn.execute(query)).mappings().all()
    if not pointers:
        return

    source = InputScope(cast(Exposure, row.exposure), row.lineage)
    edges = []
    for pointer in pointers:
        target = InputScope(pointer["exposure"], Lineage.from_json(pointer["lineage"]))
        scope = inherited_scope((source, target), build_lineage=Lineage(), minimum="external")
        link = Link(type="about", source=row.id, target=pointer["id"], basis="computed")
        edges.append({
            **_stamp(context), **_link_values(link), "id": f"edge:{uuid4().hex}",
            "unit": row.unit, "origin_room": row.origin_room, "identities": list(row.identities),
            "exposure": scope.exposure,
            "lineage": scope.lineage.to_json(),
        })
    await _register(conn, edges)
    await conn.execute(sa.insert(EDGE), edges)


async def _dependency(
    conn: AsyncConnection, stored: Stored, row: Mapping[str, Any], context: PassContext,
    semantic_at: datetime | None,
) -> None:
    if context.clock is not None or stored.base is None:
        return
    if context.occasion == "operator" and row.get("part") == DATED_PART:
        return  # that an old situation is dated changes nothing that was concluded from it
    dependents = await dependent_claims(conn, row["unit"], stored.base)
    if dependents:
        at = semantic_at or (await conn.execute(sa.select(sa.func.now()))).scalar_one()
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            row["unit"], "dependency", stored.base, at, "admission",
            room=row["origin_room"], revision_id=stored.id, dependents=dependents,
            occurrence=stored.id,
        ))


def _refuse_missed(decision: Admitted, now: datetime) -> None:
    """Refuse a newly set time that is past or lacks its weekday; a revision may restate one."""
    held = decision.base.trigger if decision.base is not None else None
    if field := missed_field(decision.row.trigger, now, held):
        raise AdmissionWriteRefusedError(Refusal("invalid_field", field))
    data = fields(decision.proposal)
    if (isinstance(data, CreateIntention) and data.without_weekday
            and starts_anew(decision.row.trigger, held)):
        raise AdmissionWriteRefusedError(Refusal("no_weekday", "trigger.at"))


def _write_clock(engine: AsyncEngine, context: PassContext) -> datetime | None:
    clock = engine.get_execution_options().get("semantic_clock")
    semantic_at = context.clock or (clock() if clock is not None else None)
    if context.ceiling is not None and (semantic_at is None or semantic_at > context.ceiling):
        return context.ceiling
    return semantic_at


def _link_values(link: Link) -> dict[str, Any]:
    return {
        "kind": "edge",
        "basis": link.basis,
        "reasoning": link.reasoning,
        "confidence": link.confidence,
        "state": "live",
        "type": link.type,
        "src_id": link.source,
        "dst_id": link.target,
    }


def _serialize(
    decision: Admitted,
    context: PassContext,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    proposal = fields(decision.proposal)
    row = decision.row
    shared = {
        **_stamp(context),
        "unit": row.unit,
        "origin_room": row.origin_room,
        "identities": list(row.identities),
        "exposure": row.exposure,
        "lineage": row.lineage.to_json(),
    }
    planes: dict[str, Any] = {
        "asserted_at": (
            sa.func.clock_timestamp() if context.occasion == "operator" else sa.func.now()
        ),
        **shared,
        "id": row.id,
        "kind": row.kind,
        "basis": row.basis,
        "state": row.state,
        "reasoning": proposal.reasoning,
        "confidence": proposal.confidence,
    }
    links = decision.links
    if isinstance(proposal, AddEdge) or decision.survivor is not None:
        planes.update(_link_values(links[0]))
        links = links[1:]
    if decision.base is not None and decision.survivor is None:
        planes["replaces"] = decision.base.id
    if isinstance(proposal, CreateClaim):
        planes.update(
            part=proposal.part,
            grade=proposal.grade,
            content=proposal.content,
            prediction=proposal.prediction,
            window_end=proposal.window_end,
            valid_from=proposal.valid_from,
            valid_to=proposal.valid_to,
            title=proposal.title,
            summary=proposal.summary,
            attribute=proposal.attribute,
            value=proposal.value,
            sort=proposal.sort,
            part_of_day=proposal.part_of_day,
        )
        if context.occasion == "operator" and proposal.told_at is not None:
            planes["occurred_at"] = proposal.told_at
        if proposal.part == SIGHTING_PART:
            planes["trace"] = proposal.provenance["trace"]
    elif isinstance(proposal, CreateEntity):
        planes.update(name=proposal.name, aliases=list(proposal.aliases))
        if row.source_ref is not None:
            planes.update(
                source_ref_kind=row.source_ref.kind, source_ref_value=row.source_ref.value,
            )
    elif isinstance(proposal, CreateIntention):
        planes.update(_intention(decision, proposal))
    elif isinstance(proposal, Retire) and row.kind == "intention":
        planes.update(ending=proposal.ending, ended_at=sa.func.now())
    edges = [{**shared, **_link_values(link), "id": f"edge:{uuid4().hex}"} for link in links]
    return planes, edges


def _intention(decision: Admitted, proposal: CreateIntention) -> dict[str, Any]:
    guard = "done_when" if proposal.form == "achieve" else "holds_while"
    condition, drop = proposal.condition, proposal.drop_when
    if condition is None:
        raise ValueError("admission leaves no intention without a condition")
    return {
        "content": proposal.content,
        "owner": decision.owner,
        "owed_to": decision.owed_to,
        "form": proposal.form,
        guard: condition.value,
        f"{guard}_form": condition.form,
        "drop_when": drop.value if drop else None,
        "drop_when_form": drop.form if drop else None,
        "trigger": proposal.trigger,
        "delivery_mode": proposal.delivery_mode,
        "deadline": proposal.deadline,
        "review_time": proposal.review_time,
        "date_moves": decision.row.date_moves,
        "event": decision.row.event.to_json() if decision.row.event is not None else None,
    }
