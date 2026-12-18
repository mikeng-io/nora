"""Append-only act and outcome items in the Cognitive Graph."""

from __future__ import annotations

import logging
from collections.abc import Set
from datetime import UTC, datetime
from typing import cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    PENDING_PASS_STIMULUS,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import SqlItemRegistration, item_graph_id
from nora.memory.adapters.admission_store import _stamp
from nora.memory.app.acts import PassItem, leftovers
from nora.memory.domain.acts import (
    Act,
    ActAuthority,
    ActIdentity,
    ActKind,
    Guarantee,
    Outcome,
    Verdict,
)
from nora.memory.domain.authored_output import without_reasoning

ACT = NORA_ACT
OUTCOME = NORA_ACT_OUTCOME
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

    async def count_since(self, executor: str, occasion: str, since: datetime) -> int:
        async with self._engine.connect() as conn:
            return (await conn.execute(sa.select(sa.func.count()).select_from(ACT).where(
                ACT.c.executor == executor, ACT.c.occasion == occasion,
                ACT.c.asserted_at >= since,
            ))).scalar_one()

    async def _find(self, executor: str, predicate: sa.ColumnElement[bool]) -> Act | None:
        act = ACT.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(
                act.executor, act.trigger_id, act.ordinal, act.act_kind, act.destination,
                act.unit, act.authority_identity, act.authority_intention, act.origin_room,
                act.guarantee, act.idempotency_key, act.fulfils,
            ).where(act.executor == executor, predicate),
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
        identity, authority = act.identity, act.authority
        stmt = insert(ACT).values(
            id=identity.id, executor=identity.executor, trigger_id=identity.trigger_id,
            ordinal=identity.ordinal, act_kind=act.kind, destination=act.destination,
            authority_identity=authority.identity, authority_intention=authority.intention,
            guarantee=act.guarantee, idempotency_key=act.key, fulfils=act.fulfils,
        ).on_conflict_do_nothing(index_elements=[ACT.c.id])
        async with self._engine.begin() as conn, conn.begin_nested() as attempt:
            if not await _current_claim(conn, authority):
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
            inserted = (await conn.execute(stmt.values(**planes).returning(ACT.c.id))).scalar()
            if inserted is None:
                await attempt.rollback()
        return inserted is not None

    def _owned(self, act: Act) -> sa.ColumnElement[bool]:
        return sa.and_(
            ACT.c.id == act.identity.id, ACT.c.unit == act.authority.unit,
            ACT.c.guarantee == act.guarantee, ACT.c.idempotency_key == act.key,
        )

    async def latest(self, act: Act) -> Outcome | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(OUTCOME.c.verdict, OUTCOME.c.result)
                .select_from(ACT.outerjoin(OUTCOME, ACT.c.id == OUTCOME.c.act_id))
                .where(self._owned(act)).order_by(OUTCOME.c.id.desc()).limit(1),
            )).first()
        if row is None:
            return None
        return Outcome(cast(Verdict, row.verdict or "uncertain"), row.result)

    async def observe(self, act: Act, outcome: Outcome) -> None:
        async with self._engine.begin() as conn:
            parent = (await conn.execute(
                sa.select(ACT).where(self._owned(act)).with_for_update(),
            )).mappings().one()
            latest = (await conn.execute(
                sa.select(OUTCOME.c.verdict).where(OUTCOME.c.act_id == parent["id"])
                .order_by(OUTCOME.c.id.desc()).limit(1),
            )).scalar()
            if latest is not None and (latest != "uncertain" or outcome.verdict == latest):
                return
            at = self._registration.semantic_now()
            planes = await self._registration.planes(
                conn, OUTCOME, unit=parent["unit"], occurred_at=at or datetime.now(UTC),
                asserted_at=at,
                identities=parent["identities"], room=parent["origin_room"],
                failed=outcome.verdict == "failed",
            )
            planes.update({column: parent[column] for column in _PROVENANCE})
            await conn.execute(sa.insert(OUTCOME).values(
                **planes, act_id=parent["id"], verdict=outcome.verdict,
                result=without_reasoning(outcome.result),
            ))
            if parent["occasion"] == "called":
                await _queue_recovery(conn, parent["unit"], parent["pass"], False,
                                      planes["occurred_at"])

    async def append_pass(
        self, authority: ActAuthority, kind: str, content: list[str] | None,
        *, ordinal: int | None = None, silence_reason: str | None = None,
        recheck_reason: str | None = None,
    ) -> None:
        context = authority.pass_context
        if context is None:
            raise ValueError("pass output requires pass provenance")
        table = NORA_PASS_OUTPUT
        key = (context.unit, context.pass_id, kind)
        row_id = item_graph_id(table.name, key if ordinal is None else (*key, ordinal),
                               context.unit)
        async with self._engine.begin() as conn:
            if kind in ("failure", "silence") and not await _current_claim(conn, authority):
                return
            at = self._registration.semantic_now()
            planes = await self._registration.planes(
                conn, table, unit=context.unit, occurred_at=at or datetime.now(UTC), asserted_at=at,
                identities=(authority.identity,), room=context.room, key=(row_id,),
            )
            planes.update(_stamp(context))
            await conn.execute(
                insert(table).values(
                    **planes, id=row_id, output_kind=kind, content=content,
                    authority_intention=authority.intention, silence_reason=silence_reason,
                    recheck_reason=recheck_reason,
                )
                .on_conflict_do_nothing(index_elements=[table.c.id]),
            )
            if context.occasion == "called":
                await _queue_recovery(conn, context.unit, context.pass_id, False,
                                      planes["occurred_at"])

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]:
        table = NORA_PASS_OUTPUT
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(table.c.output_kind, table.c.content)
                .where(table.c.unit == unit, table.c["pass"] == pass_id,
                       table.c.output_kind.in_(("expression", "silence"))),
            )
            return {row.output_kind: row.content for row in rows}

    async def settle_pass(self, authority: ActAuthority) -> None:
        context = authority.pass_context
        if context is None:
            return
        now = self._registration.semantic_now() or datetime.now(UTC)
        async with self._engine.begin() as conn:
            if context.occasion == "called":
                pending = PENDING_PASS_STIMULUS.c
                await conn.execute(sa.delete(PENDING_PASS_STIMULUS).where(
                    pending.unit == context.unit, pending.pass_id == context.pass_id,
                ))
            await publish_pass(conn, context.unit, context.pass_id, context.occasion == "proactive",
                               now)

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


async def _queue_recovery(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
) -> None:
    """Keep a recovery key with the evidence until settlement commits."""
    await conn.execute(insert(PENDING_PASS_STIMULUS).values(
        unit=unit, pass_id=pass_id, proactive=proactive, eligible_at=now,
    ).on_conflict_do_nothing())


async def publish_pass(
    conn: AsyncConnection, unit: str, pass_id: str, proactive: bool, now: datetime,
) -> None:
    """A failed append must not roll back a settled reply or replay the delivery."""
    try:
        async with conn.begin_nested():
            items = await SqlActStore.read_pass_items(conn, unit, pass_id)
            stimulus = leftovers(unit, pass_id, proactive, now, items)
            if stimulus is not None:
                await SqlGraphStimuli.append_in(conn, stimulus)
    except Exception:
        logging.getLogger(__name__).exception("Pass stimulus pending")
        await _queue_recovery(conn, unit, pass_id, proactive, now)


async def recover_pass_stimuli(
    conn: AsyncConnection, now: datetime, unit: str | None, running: Set[tuple[str, str]],
) -> None:
    pending = PENDING_PASS_STIMULUS.c
    scope = pending.unit == unit if unit is not None else sa.true()
    rows = await conn.execute(sa.delete(PENDING_PASS_STIMULUS).where(
        scope, pending.eligible_at <= now,
        sa.tuple_(pending.unit, pending.pass_id).not_in(sorted(running)),
    ).returning(*pending))
    for row in rows:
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
