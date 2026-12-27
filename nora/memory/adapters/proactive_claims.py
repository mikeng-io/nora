"""Postgres claims and reply-outcome readback for due intentions."""

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.adapters.act_store import LostRecords, publish_pass, queue_recovery
from nora.memory.adapters.ended_parents import held_intentions
from nora.memory.adapters.intention_lineage import asked_aloud
from nora.memory.domain.proactive import (
    RECHECK_UNAVAILABLE,
    DueIntention,
    ProactiveClaim,
    Unfinished,
)

S = GRAPH_STIMULUS.c
C = GRAPH_STIMULUS_CLAIM.c
_INTENTIONS = INTENTION.c
A = NORA_ACT.c
_OUTCOMES = NORA_ACT_OUTCOME.c
P = NORA_PASS_OUTPUT.c
KEY = ("unit", "kind", "graph_id", "occurrence")
_MATCH = sa.and_(*(C[key] == S[key] for key in KEY), C.claimant == "proactive")
#: A pass that ends without a reply outcome rests one minute, then twice as long after each
#: further failure: tries at 0, 1, 3, 7 ... 511 minutes, so an outage of a night loses nothing.
_FIRST_REST = timedelta(minutes=1)
_ATTEMPT_LIMIT = 10
#: What is given back without a failure says why in front of its pass id, `held:` or `stopped:`,
#: so every process gives it the same rest: this one, or none.
_HELD_REST = timedelta(minutes=5)


def _silence(unit: sa.ColumnElement, pass_id: sa.ColumnElement, reason: sa.ColumnElement):
    return sa.exists(sa.select(1).where(
        P.unit == unit, P["pass"] == pass_id, P.output_kind == "silence", reason,
    ))


def _look_told() -> sa.ColumnElement[bool]:
    """A repeating look that has told its person, before the matcher has ended it."""
    latest = (sa.select(_OUTCOMES.verdict).where(_OUTCOMES.act_id == A.id, _OUTCOMES.unit == A.unit)
              .order_by(_OUTCOMES.id.desc()).limit(1).scalar_subquery())
    stops = _INTENTIONS.trigger["recurrence"]["stop_after_delivery"].as_boolean()
    return sa.and_(sa.func.coalesce(stops, False), sa.exists(sa.select(1).where(
        A.unit == _INTENTIONS.unit, A.authority_intention == _INTENTIONS.id,
        A.act_kind == "delivery", A.fulfils.is_(True), latest == "done",
    )))


def _reply_sent(unit: sa.ColumnElement, pass_id: sa.ColumnElement) -> sa.ColumnElement[bool]:
    latest = (sa.select(_OUTCOMES.verdict).where(_OUTCOMES.act_id == A.id, _OUTCOMES.unit == A.unit)
              .order_by(_OUTCOMES.id.desc()).limit(1).scalar_subquery())
    return sa.exists(sa.select(1).where(A.unit == unit, A["pass"] == pass_id,
                                        A.act_kind == "delivery", A.fulfils.is_not(False),
                                        sa.func.coalesce(latest, "uncertain") != "failed"))


def _reply_recorded(unit: sa.ColumnElement, pass_id: sa.ColumnElement) -> sa.ColumnElement[bool]:
    return sa.or_(
        _silence(unit, pass_id, P.silence_reason.is_distinct_from(RECHECK_UNAVAILABLE)),
        _reply_sent(unit, pass_id),
    )


class Occurrence(NamedTuple):
    """A time an intention came due: whether that is settled, and whether it was really said."""

    intention: str
    trigger: object
    at: datetime
    settled: bool
    said: bool


async def published_occurrences(
    conn: AsyncConnection, unit: str, intentions: Collection[str],
) -> list[Occurrence]:
    """Each time one of `intentions` came due. It is settled when closed or parked, or taken by a
    pass that has recorded its reply."""
    settled = sa.or_(C.state.in_(("closed", "parked")), sa.and_(
        C.state == "claimed", _reply_recorded(C.unit, C.pass_id)))
    rows = await conn.execute(sa.select(
        S.graph_id, _INTENTIONS.trigger, S.eligible_at, sa.func.coalesce(settled, False),
        _reply_sent(C.unit, C.pass_id),
    ).select_from(GRAPH_STIMULUS.join(
        INTENTION, (_INTENTIONS.unit == S.unit) & (_INTENTIONS.id == S.graph_id),
    ).outerjoin(GRAPH_STIMULUS_CLAIM, _MATCH)).where(
        S.unit == unit, S.graph_id.in_(intentions), S.kind == "intention_due"))
    return [Occurrence(id_, trigger, at.astimezone(UTC), done, said)
            for id_, trigger, at, done, said in rows]


def _waiting() -> sa.Select:
    return (sa.select(S.unit, S.graph_id, S.occurrence, S.eligible_at,
                      _INTENTIONS.origin_room, _INTENTIONS.owed_to, S.source)
            .select_from(GRAPH_STIMULUS.join(
                INTENTION, (_INTENTIONS.unit == S.unit) & (_INTENTIONS.id == S.graph_id),
            ).outerjoin(GRAPH_STIMULUS_CLAIM, _MATCH))
            .where(S.kind == "intention_due", _INTENTIONS.state == "open",
                   visible_to_reads(INTENTION), sa.or_(C.state.is_(None), C.state == "released"),
                   ~_look_told()))


def free_at() -> sa.ColumnElement[datetime]:
    """When an occurrence may be tried. A stop or a restart counts no failure and asks no rest,
    since the rest of the failures before it had ended."""
    rest = sa.literal(_FIRST_REST).op("*", return_type=sa.Interval())(
        sa.func.power(2, C.attempts - 1))
    released = C.state == "released"
    return sa.case(
        (sa.and_(released, C.pass_id.startswith("held:")), C.settled + _HELD_REST),
        (sa.and_(released, C.attempts > 0, ~C.pass_id.startswith("stopped:")), C.settled + rest),
        else_=S.eligible_at,
    )


def _available(now: datetime) -> sa.Select:
    return _waiting().where(free_at() <= now)


class SqlProactiveClaims:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def recover(self, now: datetime, bound: timedelta) -> None:
        async with self._engine.begin() as conn:
            expired = (await conn.execute(sa.select(C.unit, C.pass_id).where(
                C.claimant == "proactive", C.state == "claimed", C.claimed <= now - bound,
            ).with_for_update(skip_locked=True))).all()
            if expired:
                await _settle_claims(conn, now, sa.tuple_(C.unit, C.pass_id).in_(expired))

    async def due_intentions(self, now: datetime) -> tuple[DueIntention, ...]:
        """What may be tried now. One that failed or was held back is left out while it rests."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(_available(now).order_by(
                S.eligible_at, S.unit, S.graph_id, S.occurrence,
            ))
            waiting = await held_intentions(conn)
            return tuple(DueIntention(*row) for row in rows
                         if (row.unit, row.graph_id) not in waiting)

    async def next_free(self, unit: str, now: datetime, bound: timedelta) -> datetime | None:
        """When the first of `unit`'s occurrences that cannot be tried now can be: one that
        rests, or one whose pass has had it for less than `bound`."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(_waiting().add_columns(free_at().label("free_at")).where(
                S.unit == unit, free_at() > now,
            ))
            waiting = await held_intentions(conn, unit)
            times = [row.free_at for row in rows if (row.unit, row.graph_id) not in waiting]
            claimed = await conn.scalar(sa.select(sa.func.min(C.claimed)).where(
                C.unit == unit, C.kind == "intention_due", C.claimant == "proactive",
                C.state == "claimed",
            ))
        return min([*times, *([claimed + bound] if claimed else [])], default=None)

    async def claim(self, due: DueIntention, now: datetime) -> ProactiveClaim | None:
        async with self._engine.begin() as conn:
            key = (S.unit == due.unit, S.graph_id == due.intention,
                   S.occurrence == due.occurrence)
            row = (await conn.execute(_available(now).where(*key).with_for_update(
                of=(GRAPH_STIMULUS, INTENTION), skip_locked=True,
            ))).one_or_none()
            if row is None:
                return None
            previous = await conn.scalar(sa.select(C.claimed).where(
                C.unit == due.unit, C.kind == "intention_due", C.graph_id == due.intention,
                C.occurrence == due.occurrence, C.claimant == "proactive",
            ))
            claimed = max(now, previous + timedelta(microseconds=1)) if previous else now
            claim = ProactiveClaim(due, claimed)
            stmt = insert(GRAPH_STIMULUS_CLAIM).values(
                unit=due.unit, graph_id=due.intention, occurrence=due.occurrence,
                kind="intention_due", claimant="proactive", state="claimed", claimed=claimed,
                pass_id=claim.pass_id,
            ).on_conflict_do_update(
                index_elements=[*(C[key] for key in KEY), C.claimant],
                set_={"state": "claimed", "claimed": claimed, "settled": None,
                      "pass_id": claim.pass_id}, where=C.state == "released",
            ).returning(C.pass_id)
            return claim if await conn.scalar(stmt) is not None else None

    async def asked_aloud(self, due: DueIntention) -> bool:
        async with self._engine.connect() as conn:
            return await asked_aloud(conn, due.unit, due.intention)

    async def settle(
        self, claim: ProactiveClaim, now: datetime, *, lost: int = 0, room: str | None = None,
        unfinished: Unfinished = "failed",
    ) -> str | None:
        """Settle a pass that ended; `unfinished` is why, should it have left no reply outcome."""
        unmarked = LostRecords(lost, room, claim.due.intention) if lost else None
        async with self._engine.begin() as conn:
            results = await _settle_claims(
                conn, now, *_claim_key(claim), unfinished=unfinished, lost=unmarked,
            )
            return results[0][2] if results else None


def _claim_key(claim: ProactiveClaim) -> tuple[sa.ColumnElement[bool], ...]:
    return (
        C.unit == claim.due.unit, C.kind == "intention_due", C.graph_id == claim.due.intention,
        C.occurrence == claim.due.occurrence, C.claimant == "proactive", C.pass_id == claim.pass_id,
        C.state == "claimed",
    )


async def _settle_claims(
    conn: AsyncConnection, now: datetime, *where: sa.ColumnElement[bool],
    unfinished: Unfinished = "stopped", lost: LostRecords | None = None,
) -> list[tuple[str, str, str]]:
    recorded = _reply_recorded(C.unit, C.pass_id)
    failed, mark = unfinished == "failed", f"{unfinished}:"
    attempts = C.attempts + sa.case((~recorded, 1), else_=0) if failed else C.attempts
    updated = await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(*where).values(
        state=sa.case((recorded, "closed"), (attempts >= _ATTEMPT_LIMIT, "parked"),
                      else_="released"),
        attempts=attempts,
        settled=now,
        pass_id=C.pass_id if failed else sa.case((recorded, C.pass_id), else_=mark + C.pass_id),
    ).returning(C.unit, C.pass_id, C.state))
    results = [(unit, pass_id.removeprefix(mark), state) for unit, pass_id, state in updated]
    for unit, pass_id, _ in results:
        if lost:
            # Folding now would publish a whole-looking deed; recovery marks it first.
            await queue_recovery(conn, unit, pass_id, True, now, lost)
        else:
            await publish_pass(conn, unit, pass_id, True, now)
    return results
