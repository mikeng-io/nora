"""Append-only act and outcome items in the Cognitive Graph."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_registration import Exposure, InputScope, aggregate_graph_id
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PORTAL, Lineage, room_key, split_room
from nora.domain.spoken import call_hold
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_DEED,
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    PENDING_PASS_STIMULUS,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, followed_room_hub, pointer_id
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import SqlItemRegistration, item_graph_id
from nora.infra.sql.room_holds import room_held
from nora.infra.sql.spoken_lines import call_lines, close_open_lines
from nora.memory.adapters.delivery_arbitration import series_replaced
from nora.memory.adapters.thread_stops import withdrawn
from nora.memory.app.act_scope import ActRefused
from nora.memory.app.acts import PassItem
from nora.memory.app.pass_sources import all_shown
from nora.memory.domain.acts import (
    NEVER_LEFT,
    Act,
    ActAuthority,
    ActIdentity,
    ActKind,
    Guarantee,
    Outcome,
    Verdict,
    require_full_room,
)
from nora.memory.domain.admission_proposals import PassContext
from nora.memory.domain.authored_output import without_reasoning
from nora.memory.domain.deeds import DeedItem, FoldedDeed, fold_deed
from nora.memory.domain.delivery_arbitration import STOPPED

ACT = NORA_ACT
OUTCOME = NORA_ACT_OUTCOME
_stamp = PassContext.stamp
#: The room a hold keys, from a pass's room and unit; None keeps the pass's own room.
HoldRoom = Callable[[str, str], str | None]
#: The passes whose deed is published later where they died before they could.
_RECOVERED = frozenset({"called", "live"})
_PROVENANCE = ("writer", "occasion", "pass", "trace", "model", "rev_code",
               "rev_instruction", "rev_skill", "rev_config", "rev_identity", "rev_policy")


class SqlActStore:
    def __init__(self, engine: AsyncEngine, registration: SqlItemRegistration) -> None:
        self._engine = engine
        self._registration = registration

    async def by_key(self, executor: str, key: str) -> Act | None:
        return await self._find(executor, ACT.c.idempotency_key == key)

    async def by_destination(self, executor: str, destination: str) -> Act | None:
        return await self._find(executor, ACT.c.destination == destination)

    async def count_since(
        self, executor: str, occasion: str, since: datetime, until: datetime | None = None,
    ) -> int:
        async with self._engine.connect() as conn:
            return (await conn.execute(sa.select(sa.func.count()).select_from(ACT).where(
                ACT.c.executor == executor, ACT.c.occasion == occasion,
                ACT.c.asserted_at >= since,
                sa.true() if until is None else ACT.c.asserted_at <= until,
            ))).scalar_one()

    async def _find(self, executor: str, predicate: sa.ColumnElement[bool]) -> Act | None:
        act = ACT.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(
                act.executor, act.trigger_id, act.ordinal, act.act_kind, act.destination,
                act.unit, act.authority_identity, act.authority_intention, act.origin_room,
                act.guarantee, act.idempotency_key, act.fulfils,
            ).where(act.executor == executor, predicate)
              .order_by(act.asserted_at.desc(), act.id).limit(1),
            )).mappings().one_or_none()
        if row is None:
            return None
        return Act(
            ActIdentity(row["executor"], row["trigger_id"], row["ordinal"]),
            cast(ActKind, row["act_kind"]), row["destination"],
            ActAuthority(row["unit"], row["authority_identity"], row["authority_intention"],
                         row["origin_room"]),
            cast(Guarantee, row["guarantee"]), row["idempotency_key"], row["fulfils"],
        )

    async def reserve(self, act: Act) -> bool:
        """Whether the caller begins this act: it is new, or it never left when it was kept."""
        identity, authority = act.identity, act.authority
        require_full_room(authority)
        stmt = insert(ACT).values(
            id=identity.id, executor=identity.executor, trigger_id=identity.trigger_id,
            ordinal=identity.ordinal, act_kind=act.kind, destination=act.destination,
            authority_identity=authority.identity, authority_intention=authority.intention,
            guarantee=act.guarantee, idempotency_key=act.key, fulfils=act.fulfils,
        ).on_conflict_do_nothing(index_elements=[ACT.c.id])
        async with self._engine.begin() as conn, conn.begin_nested() as attempt:
            if not await _current_claim(conn, authority):
                return False
            if act.kind == "delivery" and authority.unit and authority.intention and (
                await withdrawn(conn, authority.unit, authority.intention)
            ):
                raise ActRefused(STOPPED)
            if act.kind == "delivery" and authority.unit and authority.intention and (
                await series_replaced(conn, authority.unit, authority.intention)
            ):
                return False
            at = self._registration.semantic_now()
            planes = await self._registration.planes(
                conn, ACT, unit=authority.unit, occurred_at=at or datetime.now(UTC), asserted_at=at,
                identities=(authority.identity,), room=authority.room, key=(identity.id,),
            )
            if authority.pass_context is None:
                planes["writer"] = identity.executor
            else:
                planes.update(_stamp(authority.pass_context))
            planes.update(_made_from())
            inserted = (await conn.execute(stmt.values(**planes).returning(ACT.c.id))).scalar()
            if inserted is None:
                await attempt.rollback()
        # In doubt again before it is begun: only a try that never left either lets another follow.
        return inserted is not None or await self.observe(act, Outcome("uncertain"), again=True)

    def _owned(self, act: Act) -> sa.ColumnElement[bool]:
        return sa.and_(
            ACT.c.id == act.identity.id, ACT.c.unit == act.authority.unit,
            ACT.c.guarantee == act.guarantee, ACT.c.idempotency_key == act.key,
        )

    async def latest(self, act: Act, *, on: AsyncConnection | None = None) -> Outcome | None:
        """`on`: the connection that holds the act's lock, where the caller does."""
        async with nullcontext(on) if on else self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(OUTCOME.c.verdict, OUTCOME.c.result)
                .select_from(ACT.outerjoin(OUTCOME, ACT.c.id == OUTCOME.c.act_id))
                .where(self._owned(act)).order_by(OUTCOME.c.id.desc()).limit(1),
            )).first()
        if row is None:
            return None
        return Outcome(cast(Verdict, row.verdict or "uncertain"), row.result)

    async def observe(self, act: Act, outcome: Outcome, *, again: bool = False) -> bool:
        """Whether the outcome was added: to an act in doubt or, `again`, to one that never left."""
        async with self._engine.begin() as conn:
            parent = (await conn.execute(
                sa.select(ACT).where(self._owned(act)).with_for_update(),
            )).mappings().one_or_none()
            if parent is None:
                if again:
                    return False
                raise LookupError(act.identity.id)
            if again:
                if await self.latest(act, on=conn) != Outcome("failed", NEVER_LEFT):
                    return False
            else:
                latest = (await conn.execute(
                    sa.select(OUTCOME.c.verdict).where(OUTCOME.c.act_id == parent["id"])
                    .order_by(OUTCOME.c.id.desc()).limit(1),
                )).scalar()
                if latest is not None and (latest != "uncertain" or outcome.verdict == latest):
                    return False
            at = self._registration.semantic_now()
            context = act.authority.pass_context  # what a look did not say is no failure to repair
            unsaid = bool(context and context.look and outcome.result == NEVER_LEFT)
            settled_deed = (
                await _settled_deed_id(conn, parent["unit"], parent["pass"])
                if (
                    parent["act_kind"] == "delegation"
                    and outcome.verdict in ("done", "failed")
                    and parent["pass"] is not None
                )
                else None
            )
            planes = await self._registration.planes(
                conn, OUTCOME, unit=parent["unit"], occurred_at=at or datetime.now(UTC),
                asserted_at=at,
                identities=parent["identities"], room=parent["origin_room"],
                failed=outcome.verdict == "failed" and settled_deed is None and not unsaid,
            )
            planes.update({column: parent[column] for column in _PROVENANCE})
            # A job's result is from what the job was shown as well.
            planes["lineage"] = Lineage.from_json(parent["lineage"]).union(
                all_shown() or Lineage()).to_json()
            await conn.execute(sa.insert(OUTCOME).values(
                **planes, act_id=parent["id"], verdict=outcome.verdict,
                result=without_reasoning(outcome.result),
            ))
            if settled_deed is not None:
                await _refold_job_deed(
                    conn, parent["unit"], parent["pass"], parent["occasion"] == "proactive",
                    planes["occurred_at"], parent["id"], planes["graph_id"], parent["origin_room"],
                )
            elif parent["occasion"] in _RECOVERED:
                await queue_recovery(conn, parent["unit"], parent["pass"], False,
                                      planes["occurred_at"])
            return True

    async def append_pass(
        self, authority: ActAuthority, kind: str, content: list[str] | dict[str, Any] | None,
        *, ordinal: int | None = None, silence_reason: str | None = None,
        recheck_reason: str | None = None,
    ) -> None:
        context = authority.pass_context
        if context is None:
            raise ValueError("pass output requires pass provenance")
        async with self._engine.begin() as conn:
            if kind in ("failure", "silence") and not await _current_claim(conn, authority):
                return
            at = await self._append_in(
                conn, authority, kind, content, ordinal=ordinal,
                silence_reason=silence_reason, recheck_reason=recheck_reason,
            )
            if context.occasion in _RECOVERED:
                await queue_recovery(conn, context.unit, context.pass_id, False, at)

    async def _append_in(
        self, conn: AsyncConnection, authority: ActAuthority, kind: str,
        content: list[str] | dict[str, Any] | None, *, ordinal: int | None = None,
        silence_reason: str | None = None, recheck_reason: str | None = None,
    ) -> datetime:
        context = authority.pass_context
        if context is None:
            raise ValueError("pass output requires pass provenance")
        table = NORA_PASS_OUTPUT
        key = (context.unit, context.pass_id, kind)
        row_id = item_graph_id(table.name, key if ordinal is None else (*key, ordinal),
                               context.unit)
        at = self._registration.semantic_now()
        planes = await self._registration.planes(
            conn, table, unit=context.unit, occurred_at=at or datetime.now(UTC), asserted_at=at,
            identities=(authority.identity,), room=context.room, key=(row_id,),
        )
        planes.update(_stamp(context))
        planes.update(_made_from())
        await conn.execute(
            insert(table).values(
                **planes, id=row_id, output_kind=kind, content=content,
                authority_intention=authority.intention, silence_reason=silence_reason,
                recheck_reason=recheck_reason,
            )
            .on_conflict_do_nothing(index_elements=[table.c.id]),
        )
        return cast(datetime, planes["occurred_at"])

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]:
        table = NORA_PASS_OUTPUT
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(table.c.output_kind, table.c.content)
                .where(table.c.unit == unit, table.c["pass"] == pass_id,
                       table.c.output_kind.in_(("expression", "silence"))),
            )
            return {row.output_kind: row.content for row in rows}

    async def settle_pass(self, authority: ActAuthority, lost: int = 0) -> None:
        context = authority.pass_context
        if context is None:
            return
        now = self._registration.semantic_now() or datetime.now(UTC)
        async with self._engine.begin() as conn:
            if lost:
                # The marker the pass could not store commits with its deed, or neither does.
                await self._append_in(conn, authority, "lost_tool", {"count": lost})
            if context.occasion in _RECOVERED:
                pending = PENDING_PASS_STIMULUS.c
                await conn.execute(sa.delete(PENDING_PASS_STIMULUS).where(
                    pending.unit == context.unit, pending.pass_id == context.pass_id,
                ))
            await publish_pass(conn, context.unit, context.pass_id, context.occasion == "proactive",
                               now, look=context.look)

    @staticmethod
    async def read_pass_items(
        conn: AsyncConnection, unit: str, pass_id: str,
    ) -> tuple[PassItem, ...]:
        output = NORA_PASS_OUTPUT.c
        act, outcome = ACT.c, OUTCOME.c
        outputs = sa.select(
            output.graph_id, output.output_kind.label("kind"), output.asserted_at,
            sa.literal("nora").label("who"), sa.case(
                (output.recheck_reason.is_not(None), sa.func.jsonb_build_object(
                    "reason", output.silence_reason, "recheck_reason", output.recheck_reason,
                )),
                (output.silence_reason.is_not(None),
                 sa.func.jsonb_build_object("reason", output.silence_reason)),
                else_=output.content,
            ).label("content"), output.origin_room,
        ).where(output.unit == unit, output["pass"] == pass_id, output.state == "live",
                graph_visible(NORA_PASS_OUTPUT))
        owned = (
            act.unit == unit, act["pass"] == pass_id,
            act.state == "live", graph_visible(ACT),
        )
        acts = sa.select(
            act.graph_id, act.act_kind, act.asserted_at, sa.literal("nora"),
            sa.func.jsonb_build_object("act", act.id, "executor", act.executor,
                                       "destination", act.destination),
            act.origin_room,
        ).where(*owned)
        outcomes = sa.select(
            outcome.graph_id, sa.literal("outcome"), outcome.asserted_at, sa.literal("nora"),
            sa.func.jsonb_build_object("act", act.id, "outcome", outcome.verdict,
                                       "result", outcome.result),
            act.origin_room,
        ).select_from(OUTCOME.join(ACT, (outcome.act_id == act.id) & (outcome.unit == act.unit))
                      ).where(*owned, outcome.state == "live", graph_visible(OUTCOME))
        items = outputs.union_all(acts, outcomes).subquery()
        rows = await conn.execute(sa.select(items).where(items.c.graph_id.is_not(None))
                                  .order_by(items.c.asserted_at, items.c.graph_id))
        return tuple(PassItem(*row) for row in rows)


async def read_deed_items(
    conn: AsyncConnection, unit: str, pass_id: str,
) -> tuple[DeedItem, ...]:
    output = NORA_PASS_OUTPUT.c
    act, outcome = ACT.c, OUTCOME.c
    outputs = sa.select(
        output.graph_id, output.output_kind.label("kind"), output.asserted_at,
        output.origin_room, output.occasion,
        sa.case(
            (output.recheck_reason.is_not(None), sa.func.jsonb_build_object(
                "reason", output.silence_reason, "recheck_reason", output.recheck_reason,
            )),
            (output.silence_reason.is_not(None),
             sa.func.jsonb_build_object("reason", output.silence_reason)),
            else_=output.content,
        ).label("content"),
        output.identities, output.authority_intention, output.exposure, output.lineage,
        sa.literal(0).label("outcome_seq"),
    ).where(output.unit == unit, output["pass"] == pass_id, output.state == "live",
            graph_visible(NORA_PASS_OUTPUT))
    owned = (
        act.unit == unit, act["pass"] == pass_id,
        act.state == "live", graph_visible(ACT),
    )
    acts = sa.select(
        act.graph_id, act.act_kind, act.asserted_at, act.origin_room, act.occasion,
        sa.func.jsonb_build_object(
            "act", act.id, "executor", act.executor, "destination", act.destination,
            "fulfils", act.fulfils,
        ),
        act.identities, act.authority_intention, act.exposure, act.lineage,
        sa.literal(0).label("outcome_seq"),
    ).where(*owned)
    outcomes = sa.select(
        outcome.graph_id, sa.literal("outcome"), outcome.asserted_at,
        act.origin_room, act.occasion,
        sa.func.jsonb_build_object(
            "act", act.id, "outcome", outcome.verdict, "result", outcome.result,
        ),
        outcome.identities, act.authority_intention, outcome.exposure, outcome.lineage,
        outcome.id.label("outcome_seq"),
    ).select_from(OUTCOME.join(ACT, (outcome.act_id == act.id) & (outcome.unit == act.unit))
                  ).where(*owned, outcome.state == "live", graph_visible(OUTCOME))
    items = outputs.union_all(acts, outcomes).subquery()
    rows = await conn.execute(
        sa.select(items).where(items.c.graph_id.is_not(None))
        .order_by(items.c.asserted_at, items.c.graph_id),
    )
    found = tuple(
        DeedItem(
            row.graph_id, row.kind, row.asserted_at, row.origin_room, row.occasion,
            row.content, tuple(row.identities or ()), row.authority_intention,
            row.exposure or "internal", row.lineage, int(row.outcome_seq or 0),
        )
        for row in rows
    )
    room = _call_room(found)
    return found if room is None else (*found, *(DeedItem(
        line.graph_id, "spoken_line", line.asserted_at, room_key(PORTAL, room), "live",
        {"heard": line.is_nora and line.heard, "camera": line.camera}, line.identities,
    ) for line in await call_lines(conn, unit, room, pass_id)))


def _call_room(items: tuple[DeedItem, ...]) -> str | None:
    """The portal room of a live call, None for any other pass."""
    named = next((item.room for item in items if item.occasion == "live" and item.room), None)
    return None if named is None else split_room(named)[1]


async def write_deed(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
    items: tuple[DeedItem, ...] | None = None,
) -> tuple[str, FoldedDeed] | None:
    """Fold stored pass items into one deed row and its computed edges."""
    items = await read_deed_items(conn, unit, pass_id) if items is None else items
    folded = fold_deed(unit, pass_id, proactive, now, items)
    if folded is None or await _deed_forgotten(conn, unit, pass_id, folded.room_key):
        return None
    inputs = [
        InputScope(
            cast(Exposure, item.exposure), Lineage.from_json(item.lineage, origin=item.room),
        )
        for item in items
    ]
    graph = SqlCognitiveGraph(conn.engine)
    planes = await graph.aggregate_planes(
        conn, GRAPH_DEED, unit=unit, key=(unit, folded.pass_id, folded.room_key),
        occurred_at=folded.occurred_at, asserted_at=folded.asserted_at,
        identities=folded.identities, room=folded.origin_room,
        minimum="internal", inputs=inputs,
    )
    deed_id = cast(str, planes["graph_id"])
    row: dict[str, Any] = {
        **planes,
        "occasion": folded.occasion,
        "pass": folded.pass_id,
        "pass_id": folded.pass_id,
        "room_key": folded.room_key,
        "revision": folded.revision,
        "text": folded.text,
        "outcome": folded.outcome,
        "incomplete": folded.incomplete,
        "needs_answer": folded.needs_answer,
        "started_by": folded.started_by,
        "intention_id": folded.intention_id,
        "handoff_note_id": folded.handoff_note_id,
        "items": list(folded.items),
    }
    statement = insert(GRAPH_DEED).values(row)
    changes = {
        field: statement.excluded[field] for field in row if field not in ("unit", "graph_id")
    }
    await conn.execute(statement.on_conflict_do_update(
        index_elements=("unit", "graph_id"), set_=changes,
        where=sa.tuple_(*(GRAPH_DEED.c[field] for field in changes)).is_distinct_from(
            sa.tuple_(*changes.values()),
        ),
    ))
    await _write_deed_edges(conn, unit, deed_id, row, folded)
    return deed_id, folded


rebuild_deed = write_deed


async def _deed_forgotten(conn: AsyncConnection, unit: str, pass_id: str, room_key: str) -> bool:
    """A refold drops forgotten items, so it must not bring back a deed they withheld."""
    d = GRAPH_DEED.c
    return bool(await conn.scalar(sa.select(sa.func.nora_deed_revoked(
        d.unit, d.started_by, d.intention_id, sa.func.to_jsonb(d["items"]),
    )).where(d.unit == unit, d.pass_id == pass_id, d.room_key == room_key)))


async def _write_deed_edges(
    conn: AsyncConnection, unit: str, deed_id: str, row: dict[str, Any], folded: FoldedDeed,
) -> None:
    targets: list[tuple[str, str]] = [("cites", item_id) for item_id in folded.items]
    if folded.started_by and folded.started_by != folded.intention_id:
        targets.append(("cites", folded.started_by))
    targets.extend(("about", pointer_id(unit, "identity", person)) for person in folded.identities)
    sources = (*folded.items, *((folded.started_by,) if folded.started_by else ()))
    if hub := await followed_room_hub(conn, unit, folded.origin_room, sources):
        targets.append(("about", hub))
    targets.append(("about", pointer_id(unit, "nora", "nora")))

    e = EDGE.c
    ids = {
        aggregate_graph_id("deed_edge", (deed_id, kind, target), None): (kind, target)
        for kind, target in dict.fromkeys(targets)
    }
    await conn.execute(sa.update(EDGE).where(
        e.unit == unit, e.src_id == deed_id, e.writer == "SqlActStore",
        e.id.not_in(ids), e.state == "live",
    ).values(state="retired"))
    r = REGISTRY.c
    available = dict((await conn.execute(sa.select(r.id, r.kind).where(
        r.unit == unit, r.id.in_(tuple(target for _, target in targets)),
    ))).all())
    planes = {key: row[key] for key in (
        "origin_room", "identities", "exposure", "lineage", "occurred_at", "asserted_at",
    )}
    edges = [
        dict(planes, id=identity, unit=unit, kind="edge", basis="computed", state="live",
             type=kind, src_id=deed_id, dst_id=target, writer="SqlActStore")
        for identity, (kind, target) in ids.items()
        if (target_kind := available.get(target)) is not None and (
            (kind == "cites" and target_kind in ("item", "aggregate", "entity"))
            or (kind == "about" and target_kind == "entity")
        )
    ]
    if not edges:
        return
    await conn.execute(insert(REGISTRY).values([
        {"id": edge["id"], "unit": unit, "kind": "edge", "table_name": "edge"} for edge in edges
    ]).on_conflict_do_nothing())
    statement = insert(EDGE).values(edges)
    fields = (*planes, "state")
    await conn.execute(statement.on_conflict_do_update(
        index_elements=("id", "unit"), set_={key: statement.excluded[key] for key in fields},
        where=sa.tuple_(*(e[key] for key in fields)).is_distinct_from(
            sa.tuple_(*(statement.excluded[key] for key in fields)),
        ),
    ))


async def _settled_deed_id(conn: AsyncConnection, unit: str, pass_id: str) -> str | None:
    return await conn.scalar(
        sa.select(GRAPH_DEED.c.graph_id).where(
            GRAPH_DEED.c.unit == unit, GRAPH_DEED.c.pass_id == pass_id,
        ).limit(1),
    )


async def _refold_job_deed(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
    act_id: str, outcome_graph_id: str | None, room: str | None,
) -> None:
    result = await write_deed(conn, unit, pass_id, proactive, now)
    if result is None:
        return
    deed_id, folded = result
    await SqlGraphStimuli.append_in(conn, GraphStimulus(
        unit, "job_outcome", deed_id, now, "nora_act_outcome",
        room=room or folded.origin_room,
        revision_id=outcome_graph_id,
        dependents=(outcome_graph_id,) if outcome_graph_id else (),
        occurrence=act_id,
    ))


@dataclass(frozen=True, slots=True)
class LostRecords:
    """Tool records a pass lost but no marker stored, with the room and intention it ran for."""

    count: int
    room: str | None
    intention: str | None


async def queue_recovery(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
    lost: LostRecords | None = None,
) -> None:
    """Keep a recovery key with the evidence until settlement commits."""
    values = {} if lost is None else {
        "lost_tools": lost.count, "lost_room": lost.room, "lost_intention": lost.intention,
    }
    statement = insert(PENDING_PASS_STIMULUS).values(
        unit=unit, pass_id=pass_id, proactive=proactive, eligible_at=now, **values,
    )
    await conn.execute(statement.on_conflict_do_update(
        index_elements=[PENDING_PASS_STIMULUS.c.unit, PENDING_PASS_STIMULUS.c.pass_id],
        set_={name: statement.excluded[name] for name in values},
    ) if values else statement.on_conflict_do_nothing())


async def _restore_lost_marker(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, lost: LostRecords,
    at: datetime,
) -> None:
    """Write the marker the pass could not, stamped like the pass's own records."""
    columns = (*_PROVENANCE, "identities")
    sibling = None
    for table in (NORA_PASS_OUTPUT, ACT):
        sibling = (await conn.execute(sa.select(*(table.c[name] for name in columns)).where(
            table.c.unit == unit, table.c["pass"] == pass_id,
        ).limit(1))).first()
        if sibling is not None:
            break
    # A pass that stored nothing else is still recorded, stamped with what is known of it.
    stamp = dict(zip(columns, sibling, strict=True)) if sibling is not None else {
        "writer": "SqlActStore", "occasion": "proactive" if proactive else None,
        "pass": pass_id, "identities": [],
    }
    row_id = item_graph_id(NORA_PASS_OUTPUT.name, (unit, pass_id, "lost_tool"), unit)
    await conn.execute(insert(REGISTRY).values(
        id=row_id, unit=unit, kind="item", table_name=NORA_PASS_OUTPUT.name, occurred_at=at,
    ).on_conflict_do_nothing(index_elements=[REGISTRY.c.id, REGISTRY.c.unit]))
    await conn.execute(insert(NORA_PASS_OUTPUT).values(
        **stamp, id=row_id, graph_id=row_id, unit=unit, kind="item", basis="observed", state="live",
        exposure="internal", lineage={}, occurred_at=at, asserted_at=at,
        # The room and intention keep the deed's cause, so forgetting it withholds the deed.
        origin_room=lost.room, authority_intention=lost.intention,
        output_kind="lost_tool", content={"count": lost.count},
    ).on_conflict_do_nothing(index_elements=[NORA_PASS_OUTPUT.c.id]))


async def publish_pass(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
    *, look: bool = False,
) -> None:
    """A failed append must not roll back a settled reply or replay the delivery."""
    try:
        async with conn.begin_nested():
            items = await read_deed_items(conn, unit, pass_id)
            if (room := _call_room(items)) is not None and await close_open_lines(
                    conn, room, pass_id):
                items = await read_deed_items(conn, unit, pass_id)
            result = await write_deed(conn, unit, pass_id, proactive, now, items)
            if result is not None:
                deed_id, folded = result
                # What people said in a room that went quiet waits for reflection already, so a look
                # that said nothing to it adds nothing.
                in_vain = look and folded.outcome != "answered"
                if folded.occasion != "wake" and not in_vain:
                    stimulus = GraphStimulus(
                        unit, "leftovers", deed_id, now, "engagement",
                        room=folded.origin_room,
                        cues=("unresolved",) if proactive and folded.urgent else (),
                        dependents=folded.stimulus_items,
                        occurrence=pass_id,
                    )
                    await SqlGraphStimuli.append_in(conn, stimulus)
    except Exception:
        logging.getLogger(__name__).exception("Pass stimulus pending")
        await queue_recovery(conn, unit, pass_id, proactive, now)


async def slot_held(
    conn: AsyncConnection, room: str, unit: str, hold_room: HoldRoom | None,
) -> bool:
    """Whether a process holds the slot that `unit` speaks through in `room`."""
    return await room_held(conn, (hold_room and hold_room(room, unit)) or room)


def _made_from() -> dict[str, Any]:
    """The plane that says what the running pass makes its work from."""
    shown = all_shown()
    return {} if shown is None else {"lineage": shown.to_json()}


async def _still_running(
    conn: AsyncConnection, unit: str, pass_id: str, hold_room: HoldRoom | None,
) -> bool:
    """Whether a pass may still run: its room is held, or its person's call is."""
    items = await read_deed_items(conn, unit, pass_id)
    if (person := _call_room(items)) is not None:
        return await room_held(conn, call_hold(person))
    rooms = {item.room for item in items if item.occasion == "called" and item.room is not None}
    for room in rooms:
        if await slot_held(conn, room, unit, hold_room):
            return True
    return False


async def recover_pass_stimuli(
    conn: AsyncConnection, now: datetime, unit: str | None, hold_room: HoldRoom | None = None,
) -> None:
    """Publish each due pending pass's deed, but leave a called pass whose room is held for the
    next time. `hold_room` names the room a hold keys, from a pass's room and unit."""
    pending = PENDING_PASS_STIMULUS.c
    scope = pending.unit == unit if unit is not None else sa.true()
    due = (await conn.execute(sa.select(pending.unit, pending.pass_id).where(
        scope, pending.eligible_at <= now,
    ))).all()
    free = [(row.unit, row.pass_id) for row in due
            if not await _still_running(conn, row.unit, row.pass_id, hold_room)]
    if not free:
        return
    rows = await conn.execute(sa.delete(PENDING_PASS_STIMULUS).where(
        pending.eligible_at <= now, sa.tuple_(pending.unit, pending.pass_id).in_(free),
    ).returning(*pending))
    for row in rows:
        items = await read_deed_items(conn, row.unit, row.pass_id)
        if any(item.occasion == "called" for item in items) and not any(
            item.kind == "started" for item in items
        ):
            logging.getLogger(__name__).error("Pass deed withheld; what started it was lost")
            continue
        if row.lost_tools:
            await _restore_lost_marker(
                conn, row.unit, row.pass_id, row.proactive,
                LostRecords(row.lost_tools, row.lost_room, row.lost_intention), row.eligible_at,
            )
        await publish_pass(conn, row.unit, row.pass_id, row.proactive, row.eligible_at)


async def _current_claim(conn: AsyncConnection, authority: ActAuthority) -> bool:
    context = authority.pass_context
    if context is None or context.occasion != "proactive" or authority.intention is None:
        return True
    claim = GRAPH_STIMULUS_CLAIM.c
    return await conn.scalar(sa.select(claim.pass_id).where(
        claim.unit == context.unit, claim.pass_id == context.pass_id,
        claim.graph_id == authority.intention,
        claim.claimant == "proactive", claim.state == "claimed",
    ).with_for_update()) is not None
