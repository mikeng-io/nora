"""Read which reflections a saved database holds, and run one of them again."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory import WakeClaim, WakeGroup, WakeOutcome, WakePolicy
from nora.subject.eval_evidence import EvidenceError, current

if TYPE_CHECKING:
    from nora.app.wake_poller import WakeClaimStore
    from nora.subject.journey import JourneyDriver
    from nora.subject.obtain import SemanticClock


@dataclass(frozen=True)
class StimulusKey:
    """What of a stimulus names it in a pass id."""

    kind: str
    graph_id: str
    occurrence: str


@dataclass(frozen=True)
class PastReflection:
    pass_id: str
    claimed: datetime
    keys: tuple[StimulusKey, ...]

    def id_at(self, unit: str, instant: datetime) -> str:
        """The id a reflection of the shared rooms has when it takes these up at `instant`."""
        return WakeClaim(WakeGroup(unit, None), self.keys, instant, "settled").pass_id  # type: ignore[arg-type]


async def closed_reflections(
    url: str, unit: str, since: datetime, until: datetime,
) -> list[PastReflection]:
    """Every closed reflection of the unit's shared rooms taken up in `[since, until)`."""
    c = GRAPH_STIMULUS_CLAIM.c
    engine = create_readonly_sql_engine(url)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(c.pass_id, c.claimed, c.kind, c.graph_id, c.occurrence, c.state).where(
                    c.unit == unit, c.claimant == "wake", c.claimed >= since, c.claimed < until,
                    c.pass_id.is_not(None)))).all()
    except (sa.exc.SQLAlchemyError, OSError) as exc:
        raise EvidenceError(f"saved reflections unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    found: dict[str, list[Any]] = {}
    for row in rows:
        found.setdefault(row.pass_id, []).append(row)
    past = [
        PastReflection(pass_id, claims[0].claimed, tuple(
            StimulusKey(row.kind, row.graph_id, row.occurrence) for row in claims))
        for pass_id, claims in found.items() if all(row.state == "closed" for row in claims)
    ]
    # A direct room's pass, and one that has lost a claim since, does not answer to this id.
    return [one for one in past if one.id_at(unit, one.claimed) == one.pass_id]


async def _triggers(
    engine: AsyncEngine, unit: str, keys: Collection[tuple[str, str, str]],
) -> tuple[GraphStimulus, ...]:
    """The named triggers, in the order and the form in which a wake takes them up."""
    return tuple(replace(s, coverage=None) for s in await SqlGraphStimuli(engine).read(unit)
                 if (s.kind, s.graph_id, s.occurrence) in keys)


async def recorded_reflection(url: str, pass_id: str, cut: datetime) -> WakeClaim:
    """The claim of a past reflection as it was taken up. Refuse one that `cut` doesn't fit."""
    c, s, h = GRAPH_STIMULUS_CLAIM.c, GRAPH_STIMULUS.c, ROW_HISTORY.c
    engine = create_readonly_sql_engine(url)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(c.unit, c.kind, c.graph_id, c.occurrence, c.claimed, c.state,
                          c.trigger_rule, c.trigger_room, s.recorded_at)
                .select_from(GRAPH_STIMULUS_CLAIM.outerjoin(GRAPH_STIMULUS, sa.and_(
                    c.unit == s.unit, c.kind == s.kind, c.graph_id == s.graph_id,
                    c.occurrence == s.occurrence)))
                .where(c.claimant == "wake", c.pass_id == pass_id))).all()
            taken_up = await conn.scalar(sa.select(sa.func.min(h.recorded_at)).where(
                h.table_name == "graph_stimulus_claim", h.image["pass_id"].astext == pass_id))
        if not rows or any(row.state != "closed" or row.recorded_at is None for row in rows):
            raise EvidenceError("recorded reflection: not every trigger it closed is there")
        first = rows[0]
        stimuli = await _triggers(
            engine, first.unit, {(row.kind, row.graph_id, row.occurrence) for row in rows})
    except (sa.exc.SQLAlchemyError, OSError) as exc:
        raise EvidenceError(f"recorded reflection unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    # Why it woke stands only in its trace, and its pass does not read it.
    claim = WakeClaim(WakeGroup(first.unit, first.trigger_room), stimuli, first.claimed,
                      "settled", first.trigger_rule)
    if claim.pass_id != pass_id:
        raise EvidenceError("recorded reflection: its triggers and start give another pass id")
    if taken_up is None or not (
            max(row.recorded_at for row in rows) <= cut < min(taken_up, claim.claimed)):
        raise EvidenceError("recorded reflection: the cut is not between its last trigger and it")
    return claim


class _OneClaim:
    """Gives the wake poller this claim and no other, and keeps how its pass ended."""

    def __init__(self, store: WakeClaimStore, engine: AsyncEngine, claim: WakeClaim) -> None:
        self._store, self._engine, self._claim = store, engine, claim
        self.outcome: WakeOutcome | None = None

    async def recover(self, now: datetime, bound: timedelta, *_: Any) -> None:
        """Nothing is given back: what stood open at the cut stays as it was."""

    async def groups(
        self, now: datetime, policy: WakePolicy,
    ) -> tuple[tuple[WakeGroup, ...], int]:
        return (self._claim.group,), 0

    async def claim(self, group: WakeGroup, now: datetime, policy: WakePolicy) -> WakeClaim:
        mine = self._claim
        keys = {(s.kind, s.graph_id, s.occurrence) for s in mine.stimuli}
        if await _triggers(self._engine, group.unit, keys) != mine.stimuli:
            raise EvidenceError("recorded reflection: its triggers don't stand at the cut")
        taken = {"state": "claimed", "claimed": mine.claimed, "settled": None,
                 "pass_id": mine.pass_id, "trigger_rule": mine.trigger_rule,
                 "trigger_room": group.room}
        c = GRAPH_STIMULUS_CLAIM.c
        async with self._engine.begin() as conn:
            rows = await conn.execute(insert(GRAPH_STIMULUS_CLAIM).values([{
                "unit": s.unit, "kind": s.kind, "graph_id": s.graph_id,
                "occurrence": s.occurrence, "claimant": "wake", **taken,
            } for s in mine.stimuli]).on_conflict_do_update(
                index_elements=[c.unit, c.kind, c.graph_id, c.occurrence, c.claimant],
                set_=taken, where=c.state == "released"))
            if rows.rowcount != len(mine.stimuli):
                raise EvidenceError("recorded reflection: a trigger was taken at the cut already")
        return mine

    async def settle(self, claim: WakeClaim, outcome: WakeOutcome, now: datetime) -> int:
        self.outcome = outcome
        return await self._store.settle(claim, outcome, now)


async def play_reflection(
    driver: JourneyDriver, clock: SemanticClock, claim: WakeClaim,
) -> list[dict[str, str]]:
    """Run the claim's pass at its own start; return the triggers it finished without answering."""
    poller = driver.subject.deps.wake_poller
    if poller is None:
        raise EvidenceError("recorded reflection: the subject has no wake poller")
    clock.advance(claim.claimed)
    # The copy holds nothing of afterwards, so its reads take their live way: as of a clock an open
    # episode, a picture's look and a count read otherwise, and slowly. Look-ups stay as of it.
    if poller._runner._replaying is not True:
        raise EvidenceError("recorded reflection: the pass is not on a replay clock")
    poller._runner._replaying = False
    store = poller.wrap_store(lambda held: _OneClaim(held, driver.engine, claim))
    await poller.poll(claim.group.unit, reviews=False)
    await poller.drain()
    c = GRAPH_STIMULUS_CLAIM.c
    async with driver.engine.connect() as conn:
        left = [{"trigger": row.kind, "state": row.state} for row in await conn.execute(
            sa.select(c.kind, c.state).where(
                c.unit == claim.group.unit, c.claimant == "wake", c.pass_id == claim.pass_id,
                c.state != "closed").order_by(c.kind, c.graph_id, c.occurrence))]
    outcome = store.outcome
    state = ("not taken up" if outcome is None else
             outcome.cause if outcome.state == "failed" else "closed")
    if (evidence := current()) is not None:
        evidence.record("reflection.played", pass_id=claim.pass_id, at_us=round(
            claim.claimed.timestamp() * 1_000_000), stimuli=len(claim.stimuli), state=state,
            unanswered=left)
    if state != "closed" or any(row["state"] == "claimed" for row in left):
        raise EvidenceError(f"recorded reflection did not finish ({state})")
    return left
