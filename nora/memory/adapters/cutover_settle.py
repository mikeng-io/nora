"""Settle what production changed under the imported graph, with the release's own code.

It runs once on the import's result: the revocation overlays, the pre-graph disputes, one recount
of every claim's support, the open reminders, the gap's arrivals, and then search and readiness.
Every step calls the release's own writer or rebuilder; the catch-up adds only the reminder plan.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.lineage import BODY, Lineage, room_key
from nora.infra.sql.aggregate_revocations import backfill_aggregate_revocations
from nora.infra.sql.claim_revocation_prepare import rebuild_claim_revocations
from nora.infra.sql.cognitive_graph_schema import CLAIM, CLAIM_SUPPORT, EDGE, INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.graph_replay_prepare import backfill_receipt_inputs, bootstrap_ready
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.item_registration import DEFAULT_EMISSION_POLICY, SqlItemRegistration
from nora.infra.sql.media_revocation_prepare import backfill_media_revocations
from nora.infra.sql.reminders import _row_to_reminder
from nora.infra.sql.schema import PROFILE_DISPUTE, REMINDERS
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.cutover_vectors import VectorSource, copy_vectors
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.memory.adapters.legacy_agenda import insert_agenda_intention
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_settle import (
    Obligation,
    Place,
    SettleQuestion,
    SettleRulings,
    plan_reminders,
    refuse_wrong_rulings,
    require_ruled,
)
from nora.subject.window_mark import mark_gap

WRITER = "cutover_settle"
_MARK = "nora cutover settle"
_DONE = "nora cutover settle: finished"
_SILENT = {"delivery_mode": "when_it_comes_up", "trigger": None}


class _Room(Protocol):
    @property
    def unit(self) -> str | None: ...
    @property
    def primary_id(self) -> str: ...


class Rooms(Protocol):
    """The candidate policy's rooms, as the release's delivery recheck reads them."""

    def conversation(self, platform: str, conversation_id: str) -> _Room | None: ...


@dataclass(frozen=True, slots=True)
class SettleInputs:
    """What production's configuration says, read by the command that runs the settle."""

    stop: datetime
    #: A pre-graph dispute recorded after it is listed; the snapshot holds those recorded by then.
    snapshot_at: datetime
    #: Each unit's first backfill instant: the gap is everything since.
    backfill_began: Mapping[str, datetime]
    rooms: Rooms
    person: Callable[[str], str]
    registration: SqlItemRegistration
    self_ids: Callable[[str], frozenset[str]]
    opted_out: frozenset[str]
    emission: EmissionPolicy = DEFAULT_EMISSION_POLICY
    #: Without it every search row waits for the embedding worker.
    vectors: VectorSource | None = None


@dataclass(frozen=True, slots=True)
class SettlePlan:
    owed: tuple[Obligation, ...]
    questions: tuple[SettleQuestion, ...]
    proactive: int


@dataclass(frozen=True, slots=True)
class SettleReport:
    recounted: int
    support_changed: int
    disputes: int
    forgets: int
    forgets_refused: int
    silenced: int
    owed: int
    proactive: int
    gap: Mapping[str, Mapping[str, int]]
    vectors: Mapping[str, int]


async def plan_settle(
    engine: AsyncEngine, inputs: SettleInputs, rulings: SettleRulings = SettleRulings(),  # noqa: B008
) -> SettlePlan:
    """List what waits for the operator, and refuse a ruling that fits nothing. Writes nothing."""
    async with engine.connect() as conn:
        rows = [_row_to_reminder(row) for row in await conn.execute(sa.select(REMINDERS))]
        disputes = await _disputes(conn, inputs.snapshot_at)
    plan = plan_reminders(
        [(row, reminder_place(inputs.rooms, row.platform, row.conversation_id)) for row in rows],
        stop=inputs.stop, rulings=rulings,
    )
    asked = [*plan.questions, *(SettleQuestion("dispute", row["id"]) for row in disputes)]
    # A reminder made under a retired id is owed to the person it became.
    owed = tuple(replace(item, reminder=replace(
        item.reminder, requester_person_id=inputs.person(item.reminder.requester_person_id),
    )) for item in plan.owed)
    questions = tuple(sorted(asked))
    refuse_wrong_rulings(questions, rulings)
    await _dispute_targets(engine, inputs, rulings, _intake(engine, inputs))
    return SettlePlan(owed, questions, plan.proactive)


async def settle(
    engine: AsyncEngine, inputs: SettleInputs, rulings: SettleRulings,
) -> SettleReport:
    """Settle the result once. Refuses an unruled case before writing, and a settled database."""
    plan = await plan_settle(engine, inputs, rulings)
    require_ruled(plan.questions, rulings)
    intake = _intake(engine, inputs)
    targets = await _dispute_targets(engine, inputs, rulings, intake)
    async with engine.begin() as conn:
        await _claim_the_run(conn)
    async with engine.begin() as conn:
        await _hold_visibility(conn)
        await rebuild_claim_revocations(conn)
    await backfill_media_revocations(engine)
    await backfill_aggregate_revocations(engine)
    # The writers run as on any day; the recount after them is the last word on every claim.
    disputes, forgets, refused = await _apply_disputes(intake, targets)
    recounted, changed = await _recount(engine)
    async with engine.begin() as conn:
        await _hold_visibility(conn)
        silenced = await _silence(conn, inputs.stop)
        for owed in plan.owed:
            await _owe(conn, owed)
    gap: dict[str, Mapping[str, int]] = {}
    for unit, since in sorted(inputs.backfill_began.items()):
        async with engine.begin() as conn:
            gap[unit] = await mark_gap(
                conn, engine, unit=unit, since=since, registration=inputs.registration,
                self_ids=inputs.self_ids, opted_out=inputs.opted_out,
            )
    async with engine.begin() as conn:
        await _hold_visibility(conn)
        for unit in await _units(conn):
            await rebuild_graph_search(conn, unit)
    vectors = await copy_vectors(engine, inputs.vectors) if inputs.vectors else {}
    await backfill_receipt_inputs(engine)
    await bootstrap_ready(engine, inputs.emission)
    async with engine.begin() as conn:
        await _set_mark(conn, _DONE)
    return SettleReport(
        recounted, changed, disputes, forgets, refused, silenced, len(plan.owed), plan.proactive,
        gap, vectors,
    )


def reminder_place(rooms: Rooms, platform: str, conversation_id: str) -> Place | None:
    """The unit and the room key the delivery recheck compares, or None when no unit holds it."""
    room = rooms.conversation(platform, conversation_id)
    if room is None or not room.unit:
        return None
    return Place(room.unit, room_key(platform, room.primary_id))


class _RecountAfter(SqlClaimSupport):
    """The forget writer's own recount, left to the settle's one pass over every claim."""

    async def rebuild_revoked(
        self, conn: AsyncConnection, unit: str, targets: Sequence[str], at: datetime,
    ) -> None:
        del conn, unit, targets, at


async def _hold_visibility(conn: AsyncConnection) -> None:
    """One lock for the transaction instead of one per row, which runs Postgres out of locks."""
    await conn.execute(sa.text("SELECT nora_graph_visibility_hold()"))


def _intake(engine: AsyncEngine, inputs: SettleInputs) -> SqlMemoryIntake:
    graph = SqlCognitiveGraph(engine)
    return SqlMemoryIntake(
        engine, inputs.registration, graph, support=_RecountAfter(engine, graph),
    )


async def _claim_the_run(conn: AsyncConnection) -> None:
    """A database the settle has started on is never settled again: the next run takes a new one."""
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(_MARK, 0))))
    if await _mark(conn) in (_MARK, _DONE):
        raise GraphImportError("already_settled", "this database's settle has started before")
    await _set_mark(conn, _MARK)


async def settle_finished(conn: AsyncConnection) -> bool:
    """Whether a settle ran to its end here. One that stopped halfway leaves only its first mark."""
    return await _mark(conn) == _DONE


async def _mark(conn: AsyncConnection) -> str | None:
    return await conn.scalar(sa.text(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database"
        " WHERE datname = current_database()",
    ))


async def _set_mark(conn: AsyncConnection, mark: str) -> None:
    name = await conn.scalar(sa.select(sa.func.current_database()))
    quoted = conn.dialect.identifier_preparer.quote(str(name))
    await conn.exec_driver_sql(f"COMMENT ON DATABASE {quoted} IS '{mark}'")


async def _recount(engine: AsyncEngine) -> tuple[int, int]:
    """Count every live or awaiting claim's support once, with the release's own tally."""
    async with engine.begin() as conn:
        return await recount_claims(conn, engine)


async def recount_claims(conn: AsyncConnection, engine: AsyncEngine) -> tuple[int, int]:
    """How many claims were counted, and how many of those counts changed."""
    support = SqlClaimSupport(engine, SqlCognitiveGraph(engine))
    recounted = changed = 0
    at = (await conn.execute(sa.select(sa.func.now()))).scalar_one()
    for unit in await _units(conn):
        await lock_claim_unit(conn, unit)
        c, s = CLAIM.c, CLAIM_SUPPORT.c
        before = dict((await conn.execute(sa.select(s.claim_id, s.support_count).where(
            s.unit == unit,
        ))).tuples().all())
        claims = await conn.scalars(sa.select(c.id).where(
            c.unit == unit, c.state.in_(("live", "awaiting_weighing")),
        ).order_by(c.id))
        for claim_id in claims.all():
            count = await support.rebuild(unit=unit, claim_id=claim_id, at=at, conn=conn)
            recounted += count is not None
            changed += count is not None and count != before.get(claim_id, 0)
    return recounted, changed


async def _disputes(conn: AsyncConnection, since: datetime) -> list[sa.RowMapping]:
    """Rows recorded since the snapshot: the dump's own boundary, not the request's own time."""
    p = PROFILE_DISPUTE.c
    rows = await conn.execute(sa.select(p.id, p.unit, p.kind, p.disputed_by, p.written_at).where(
        p.recorded_at > since,
    ).order_by(p.recorded_at, p.id))
    return list(rows.mappings())


@dataclass(frozen=True, slots=True)
class _Target:
    unit: str
    kind: str
    author: str
    claim_id: str
    identities: tuple[str, ...]
    at: datetime


async def _dispute_targets(
    engine: AsyncEngine, inputs: SettleInputs, rulings: SettleRulings, intake: SqlMemoryIntake,
) -> list[_Target]:
    """Every ruled claim, resolved before anything is written."""
    async with engine.connect() as conn:
        rows = await _disputes(conn, inputs.snapshot_at)
    targets = []
    for row in rows:
        for claim_id in rulings.disputes.get(row["id"], ()):
            identities = await intake.claim_identities(unit=row["unit"], claim_id=claim_id)
            if identities is None:
                raise GraphImportError(
                    "invalid_ruling", "a ruling names a claim its unit doesn't hold",
                    details=(f"dispute:{row['id']}",),
                )
            targets.append(_Target(
                row["unit"], row["kind"], inputs.person(row["disputed_by"]), claim_id, identities,
                datetime.fromtimestamp(row["written_at"] / 1000, UTC),
            ))
    return targets


async def _apply_disputes(
    intake: SqlMemoryIntake, targets: list[_Target],
) -> tuple[int, int, int]:
    """Each keeps its kind and goes through the release's writer, as `graph_dispute` does."""
    disputes = forgets = refused = 0
    for t in targets:
        if t.kind == "dispute":
            await intake.dispute(unit=t.unit, author=t.author, claim_id=t.claim_id, at=t.at)
            disputes += 1
        elif t.author not in t.identities:
            refused += 1
        else:
            await intake.forget(unit=t.unit, author=t.author, targets=(t.claim_id,), at=t.at)
            forgets += 1
    return disputes, forgets, refused


async def _silence(conn: AsyncConnection, at: datetime) -> int:
    """Every imported intention that chooses its moment comes up only with its subject now."""
    i = INTENTION.c
    rows = await conn.execute(sa.select(i.unit, i.id).where(
        i.state == "open", i.delivery_mode == "choose_moment", visible_to_reads(INTENTION),
    ).order_by(i.unit, i.id))
    heads = rows.tuples().all()
    for unit, intention_id in heads:
        await _revise(conn, unit, intention_id, at, _SILENT)
    return len(heads)


async def _owe(conn: AsyncConnection, owed: Obligation) -> None:
    row = owed.reminder
    graph_id = _derived("reminder", owed.key)
    if not await insert_agenda_intention(conn, graph_id, {
        "unit": owed.place.unit, "origin_room": owed.place.room,
        "lineage": Lineage.of({BODY: ()}).to_json(), "identities": [row.requester_person_id],
        "owner": "nora", "owed_to": row.requester_person_id, "asserted_at": row.created_at,
        "done_when_form": "act_event", "done_when": {"own_delivery": True},
        "delivery_mode": "choose_moment", "trigger": owed.trigger,
    }, text=row.text, writer=WRITER):
        raise GraphImportError("target_conflict", f"{graph_id} is there already")


async def _revise(
    conn: AsyncConnection, unit: str, intention_id: str, at: datetime,
    changes: Mapping[str, Any],
) -> None:
    """Replace the head by a revision that keeps its other relations and its history."""
    i, e = INTENTION.c, EDGE.c
    old = (await conn.execute(sa.select(INTENTION).where(
        i.unit == unit, i.id == intention_id,
    ).with_for_update())).mappings().one()
    new_id = _derived("revision", intention_id)
    await _register(conn, unit, "intention", new_id)
    await conn.execute(sa.insert(INTENTION).values({
        **old, "id": new_id, "replaces": intention_id, "asserted_at": at, "writer": WRITER,
        **changes,
    }))
    await conn.execute(sa.update(INTENTION).where(
        i.unit == unit, i.id == intention_id,
    ).values(state="superseded"))
    edges = (await conn.execute(sa.select(EDGE).where(
        e.unit == unit, e.src_id == intention_id, e.state == "live",
    ).order_by(e.id))).mappings().all()
    for edge in edges:
        edge_id = _derived("edge", edge["id"]).replace("intention:", "edge:", 1)
        await _register(conn, unit, "edge", edge_id)
        await conn.execute(sa.insert(EDGE).values({
            **edge, "id": edge_id, "src_id": new_id, "asserted_at": at, "writer": WRITER,
        }))


async def _register(conn: AsyncConnection, unit: str, kind: str, graph_id: str) -> None:
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=unit, kind=kind, table_name=kind,
    ))


async def _units(conn: AsyncConnection) -> list[str]:
    return sorted(await conn.scalars(sa.select(REGISTRY.c.unit).distinct()))


def _derived(role: str, key: str) -> str:
    return f"intention:{uuid5(NAMESPACE_URL, f'nora/cutover/{role}/{key}').hex}"
