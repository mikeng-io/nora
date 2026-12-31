"""Run a bounded unit window to completion through the real wake poller."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

import nora.memory as memory
from nora.agent.lineage import LineagePolicy
from nora.app.wake_poller import wake_policy
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.schema import MESSAGES, ROW_HISTORY
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import JourneyDriver
from nora.subject.obtain import SemanticClock
from nora.subject.window_mark import chat_stimuli


def connection_clock(conn: AsyncConnection) -> datetime | None:
    """Return the semantic clock bound to `conn`, or `None` when unclocked."""
    return sql_clock(conn, None)


class WindowStopped(Exception):  # noqa: N818 -- a requested stop, not a failure
    """The caller asked the window to stop; every wake it started has settled."""


class WindowFailedError(EvidenceError):
    """A window stop callers classify by `reason`; the message adds what held it."""

    def __init__(self, reason: str, held_by: str) -> None:
        super().__init__(f"{reason} ({held_by})")
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RecordedWake:
    """One wake attempt observed during a window run."""

    pass_id: str
    claimed_at: datetime
    item_count: int
    state: str


@dataclass(frozen=True, slots=True)
class WindowRun:
    """Completed window summary: wakes observed and legitimate unclaimed context."""

    unit: str
    since: datetime
    until: datetime
    wakes: tuple[RecordedWake, ...]
    unclaimed_context: int


async def _opening_state(
    engine: AsyncEngine, unit: str,
) -> tuple[
    frozenset[tuple[str, str, str]],
    frozenset[tuple[str, str, str]],
    frozenset[str],
    int,
]:
    c, h = GRAPH_STIMULUS_CLAIM.c, ROW_HISTORY.c
    async with engine.connect() as conn:
        wake_parked = frozenset(
            (r.kind, r.graph_id, r.occurrence)
            for r in await conn.execute(sa.select(c.kind, c.graph_id, c.occurrence).where(
                c.unit == unit, c.claimant == "wake", c.state == "parked",
            ))
        )
        proactive_parked = frozenset(
            (r.kind, r.graph_id, r.occurrence)
            for r in await conn.execute(sa.select(c.kind, c.graph_id, c.occurrence).where(
                c.unit == unit, c.claimant == "proactive", c.state == "parked",
            ))
        )
        wake_passes = frozenset(await conn.scalars(sa.select(c.pass_id).where(
            c.unit == unit, c.claimant == "wake",
        ).distinct()))
        history_id = int(await conn.scalar(sa.select(sa.func.coalesce(sa.func.max(h.id), 0))) or 0)
    return wake_parked, proactive_parked, wake_passes, history_id


async def _proactive_due(
    conn: AsyncConnection, unit: str, until: datetime,
) -> list[tuple[str, datetime, datetime]]:
    """Each open plan due by `until` and not taken up: its id, since when, and when to try it."""
    s, c, i = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c, INTENTION.c
    match = sa.and_(
        c.unit == s.unit, c.kind == s.kind, c.graph_id == s.graph_id,
        c.occurrence == s.occurrence, c.claimant == "proactive",
    )
    due = await conn.execute(
        sa.select(s.graph_id, s.eligible_at, memory.wire.reminder_free_at())
        .select_from(
            GRAPH_STIMULUS.join(INTENTION, (i.unit == s.unit) & (i.id == s.graph_id))
            .outerjoin(GRAPH_STIMULUS_CLAIM, match),
        )
        .where(
            s.unit == unit, s.kind == "intention_due", s.eligible_at <= until,
            i.state == "open", visible_to_reads(INTENTION),
            sa.or_(c.state.is_(None), c.state == "released"),
        ),
    )
    # A held child waits for its wake, so the poller would never take it up.
    held = await memory.wire.held_intentions(conn, unit)
    return [(graph_id, since, at) for graph_id, since, at in due if (unit, graph_id) not in held]


async def _proactive_state(
    engine: AsyncEngine, unit: str, until: datetime,
    ignore_parked: frozenset[tuple[str, str, str]],
) -> tuple[bool, bool, datetime | None]:
    """Return `(in_flight, has_new_parked, next_due_at)` for `unit`'s proactive claims."""
    c = GRAPH_STIMULUS_CLAIM.c
    async with engine.connect() as conn:
        active = (await conn.execute(sa.select(c.kind, c.graph_id, c.occurrence, c.state).where(
            c.unit == unit, c.claimant == "proactive", c.state.in_(("claimed", "parked")),
        ))).all()
        in_flight = any(r.state == "claimed" for r in active)
        parked = any(
            r.state == "parked" and (r.kind, r.graph_id, r.occurrence) not in ignore_parked
            for r in active
        )
        # The time is past `until` when all that is left rests.
        next_due = min((at for *_, at in await _proactive_due(conn, unit, until)), default=None)
    return in_flight, parked, next_due


async def _recorded_wakes(
    engine: AsyncEngine, unit: str, opening_passes: frozenset[str], history_after: int,
) -> tuple[RecordedWake, ...]:
    """Read every wake pass claimed or released during this window."""
    c, h = GRAPH_STIMULUS_CLAIM.c, ROW_HISTORY.c
    async with engine.connect() as conn:
        current_rows = (await conn.execute(sa.select(
            c.pass_id, sa.func.min(c.claimed).label("claimed"),
            sa.func.count().label("items"), sa.func.min(c.state).label("state"),
        ).where(
            c.unit == unit, c.claimant == "wake",
        ).group_by(c.pass_id))).all()
        released_rows = (await conn.execute(sa.select(
            h.image["pass_id"].astext.label("pass_id"),
            h.image["claimed"].astext.label("claimed"),
            h.row_key,
        ).where(
            h.id > history_after,
            h.table_name == "graph_stimulus_claim",
            h.image["unit"].astext == unit,
            h.image["claimant"].astext == "wake",
            h.image["state"].astext == "released",
        ))).all()
    wakes: dict[str, RecordedWake] = {}
    released_by_pass: dict[str, tuple[datetime, set[str]]] = {}
    for row in released_rows:
        pass_id = str(row.pass_id or "")
        if not pass_id or pass_id in opening_passes:
            continue
        claimed_at = datetime.fromisoformat(str(row.claimed))
        row_key = str(row.row_key)
        prev = released_by_pass.get(pass_id)
        if prev is None:
            released_by_pass[pass_id] = (claimed_at, {row_key})
        else:
            prev[1].add(row_key)
            if claimed_at < prev[0]:
                released_by_pass[pass_id] = (claimed_at, prev[1])
    for pass_id, (claimed_at, keys) in released_by_pass.items():
        wakes[pass_id] = RecordedWake(
            pass_id=pass_id, claimed_at=claimed_at, item_count=len(keys), state="released",
        )
    for row in current_rows:
        if row.pass_id in opening_passes:
            continue
        wakes[row.pass_id] = RecordedWake(
            pass_id=str(row.pass_id),
            claimed_at=row.claimed,
            item_count=int(row.items),
            state=str(row.state),
        )
    return tuple(sorted(wakes.values(), key=lambda w: (w.claimed_at, w.pass_id)))


async def _tick_observe(driver: JourneyDriver, clock: SemanticClock) -> None:
    observe = getattr(driver.subject.deps, "graph_observe", None)
    if observe is not None:
        # The driven unit only: a window never publishes, matches or verifies another's work.
        clock.check_window("observe")
        await observe.tick(driver.subject.unit)
        clock.check_window("observe")


async def _drain_poller(driver: JourneyDriver, poller: Any) -> None:
    driver._require_running()
    await poller.drain()
    driver._require_running()


def _next_poller_tick(since: datetime, at: datetime, tick_seconds: float) -> datetime:
    """Next poller tick at or after `at` on a grid anchored at `since` with step `tick_seconds`."""
    if tick_seconds <= 0 or at <= since:
        return at
    step_us = round(tick_seconds * 1_000_000)
    if step_us <= 0:
        return at
    elapsed_us = (at - since) // timedelta(microseconds=1)
    ticks = (elapsed_us + step_us - 1) // step_us
    return since + timedelta(microseconds=ticks * step_us)


async def first_chat_wake(
    url: str, *, platform: str, room: str, since: datetime, until: datetime,
    config: CognitionConfig, self_ids: Callable[[str], frozenset[str]],
    access: memory.wire.RetrievalAccess,
) -> datetime | None:
    """Find the unit's first admissible poll, each direct room apart from the shared rooms.

    It looks through the sweep for short-window diagnostics.
    """
    policy = wake_policy(config)
    engine = create_readonly_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            m = MESSAGES.c
            units = (await conn.scalars(sa.select(m.unit).distinct().where(
                m.platform == platform, m.conversation_id == room, m.unit.is_not(None),
                visible_message_parent(),
            ))).all()
            if len(units) != 1:
                raise EvidenceError("reflection anchor must resolve to one saved unit")
            unit = units[0]
            history = await memory.wire.wake_history(conn, unit)
            stimuli = await chat_stimuli(
                conn, unit=unit, since=since, self_ids=self_ids,
                until=max(until, since + timedelta(seconds=policy.sweep_seconds)),
            )
            history = replace(history, triggers=await memory.wire.spent_triggers(
                conn, unit, since, policy, stimuli,
            ))
    finally:
        await engine.dispose()
    _, keys, direct = await access.unit_room_index(unit)
    lanes: dict[str | None, list[tuple[GraphStimulus, int]]] = defaultdict(list)
    for stimulus in stimuli:
        if stimulus.room is not None and stimulus.room not in keys:
            # The run refuses a window holding one; a later arrival only informs the diagnostic.
            if stimulus.eligible_at <= until:
                _refuse_wake_step("unplaced")
            continue
        lane = keys[stimulus.room] if stimulus.room in direct else None
        lanes[lane].append((stimulus, 0))

    def first_poll(
        lane: str | None, pending: Sequence[tuple[GraphStimulus, int]],
    ) -> datetime | None:
        now = since
        while step := memory.next_wake(pending, history, now, policy, target=None, room=lane):
            tick = _next_poller_tick(since, step[0], config.tick_seconds)
            if tick == step[0]:
                return tick
            # An arrival before the poll can restart the quiet period.
            now = tick
        return None

    polls = (first_poll(lane, pending) for lane, pending in lanes.items())
    return min((at for at in polls if at is not None), default=None)


def _last_poller_tick(since: datetime, until: datetime, tick_seconds: float) -> datetime:
    """Latest poller tick at or before `until` on the grid anchored at `since`."""
    if tick_seconds <= 0 or until <= since:
        return until
    step_us = round(tick_seconds * 1_000_000)
    if step_us <= 0:
        return until
    elapsed_us = (until - since) // timedelta(microseconds=1)
    return since + timedelta(microseconds=(elapsed_us // step_us) * step_us)


def _is_poller_tick(since: datetime, at: datetime, tick_seconds: float) -> bool:
    """Whether `at` lands on the poller tick grid anchored at `since`."""
    return at >= since and _next_poller_tick(since, at, tick_seconds) == at


def _step_candidates(
    step: Any, review_step: tuple[datetime, str] | None, proactive_due: datetime | None, *,
    heartbeat_on: bool,
    since: datetime, until: datetime, last_tick: datetime, tick_seconds: float,
) -> list[tuple[datetime, str]]:
    candidates: list[tuple[datetime, str]] = []
    if step.status == "advance" and step.at is not None and step.rule is not None:
        target_at = (
            step.at if step.rule == "clock_publication"
            else _next_poller_tick(since, step.at, tick_seconds)
        )
        limit = until if step.rule == "clock_publication" else last_tick
        if target_at <= limit:
            candidates.append((target_at, step.rule))
    if review_step is not None:
        review_at = _next_poller_tick(since, review_step[0], tick_seconds)
        if review_at <= last_tick:
            candidates.append((review_at, review_step[1]))
    if heartbeat_on and proactive_due is not None and proactive_due <= until:
        candidates.append((proactive_due, "proactive_due"))
    return candidates


def has_poller_tick(since: datetime, after: datetime, at: datetime, tick_seconds: float) -> bool:
    """Whether the grid anchored at `since` has a tick in `(after, at]`."""
    return _last_poller_tick(since, at, tick_seconds) > after


async def _run_candidate(
    driver: JourneyDriver, poller: Any, clock: SemanticClock,
    advance: Callable[[datetime, str], None], at: datetime, rule: str,
    *, poll_on_clock: bool, on_the_way: Callable[[datetime], Awaitable[None]] | None,
) -> bool:
    """Execute one scheduled step; return whether `poller.poll()` ran at `at`."""
    if on_the_way is not None:
        await on_the_way(at)
    if at > clock():
        advance(at, rule)
    await _tick_observe(driver, clock)
    if rule == "clock_publication" and not poll_on_clock:
        return False
    if rule == "proactive_due":
        proactive = getattr(driver.subject.deps, "proactive_poller", None)
        if proactive is not None:
            await proactive.poll()
        else:
            await asyncio.sleep(min(driver.subject.cfg.heartbeat.tick_seconds, 0.05))
        await _tick_observe(driver, clock)
        return False
    await poller.poll(driver.subject.unit)
    await _drain_poller(driver, poller)
    await _tick_observe(driver, clock)
    return True


DEFAULT_MAX_WAKES = 100


def _refuse_wake_step(status: str) -> None:
    """A wake step the window cannot wait out fails closed, naming the claim."""
    if status == "parked":
        raise WindowFailedError(
            "window wake claim parked", "graph_stimulus_claim claimant=wake state=parked")
    if status == "stranded":
        raise WindowFailedError("window ended with stranded released wake claim",
                            "graph_stimulus_claim claimant=wake state=released")
    if status == "unplaced":
        raise EvidenceError("window wake stimulus has unplaced room")


def _candidate_owner(rule: str, wake_status: str) -> str:
    """What a timeout during this step would be waiting on."""
    if rule == "proactive_due":
        return "graph_stimulus_claim claimant=proactive no active claim"
    return f"graph_stimulus_claim claimant=wake last_step={wake_status}"


def _record_wakes(unit: str, wakes: Sequence[Any]) -> None:
    if (evidence := current()) is not None:
        for wake in wakes:
            evidence.record(
                "window.wake", unit=unit, pass_id=wake.pass_id,
                at_ms=int(wake.claimed_at.timestamp() * 1000),
                item_count=wake.item_count, state=wake.state,
            )


async def run_window(
    driver: JourneyDriver, clock: SemanticClock, *, since: datetime, until: datetime,
    advance: Callable[[datetime, str], None],
    timeout_seconds: float = 300.0, max_steps: int = 200, max_wakes: int = DEFAULT_MAX_WAKES,
    stop: Callable[[], bool] | None = None,
    on_the_way: Callable[[datetime], Awaitable[None]] | None = None, goes_on: bool = False,
    nearer: Callable[[datetime], Awaitable[datetime]] | None = None,
) -> WindowRun:
    """Advance `(since, until]` through the real wake poller. `stop`: read after each drain, raises
    `WindowStopped`. `on_the_way`: brings in what happens up to each jump. `nearer`: an earlier end
    by what she has done. The unit `goes_on` after the end: `left_undone` tells what stays."""
    if since.utcoffset() is None or until.utcoffset() is None or until <= since:
        raise EvidenceError("window requires aware instants with since < until")
    clock.begin_window(until)
    poller = driver.subject.deps.wake_poller
    if poller is None:
        raise EvidenceError("window: wake poller unavailable")
    unit = driver.subject.unit
    engine = driver.engine
    heartbeat_on = driver.subject.cfg.heartbeat.enabled
    tick_seconds = float(driver.subject.cfg.cognition.tick_seconds)
    last_tick = _last_poller_tick(since, until, tick_seconds)
    opening_wake, opening_proactive, opening_passes, hist_id = (
        await _opening_state(engine, unit)
    )
    if clock() < since:
        advance(since, "window_start")
    await _tick_observe(driver, clock)
    steps = 0
    unclaimed_context = 0
    last_polled_tick: datetime | None = None
    owner = "graph_stimulus_claim no read completed"
    try:
        async with asyncio.timeout(timeout_seconds):
            while True:
                driver._require_running()
                await _drain_poller(driver, poller)
                if stop is not None and stop():
                    raise WindowStopped
                # Heartbeat off: nothing here claims proactive work, so none is waited on;
                # a claim a dead process left is the backfill's finalize to settle.
                proactive_busy, proactive_parked, proactive_due = (
                    await _proactive_state(engine, unit, until, opening_proactive)
                    if heartbeat_on else (False, False, None)
                )
                if proactive_parked:
                    raise WindowFailedError("window proactive claim parked",
                                        "graph_stimulus_claim claimant=proactive state=parked")
                if proactive_busy:
                    owner = "graph_stimulus_claim claimant=proactive state=claimed"
                    await asyncio.sleep(0.02)
                    continue
                if nearer is not None and (end := await nearer(until)) < until:
                    until = max(end, clock())
                    last_tick = _last_poller_tick(since, until, tick_seconds)
                step = await poller.next_window_step(
                    unit, clock(), until, ignore_parked=opening_wake, claim_until=last_tick,
                )
                if not (goes_on and step.status == "stranded"):
                    _refuse_wake_step(step.status)
                if step.status == "busy":
                    owner = "graph_stimulus_claim claimant=wake state=claimed"
                    await asyncio.sleep(0.02)
                    continue
                review_step = await poller.next_review_step(unit, clock(), last_tick)
                candidates = _step_candidates(
                    step, review_step, proactive_due,
                    heartbeat_on=heartbeat_on,
                    since=since, until=until, last_tick=last_tick, tick_seconds=tick_seconds,
                )
                if candidates:
                    at, rule = min(
                        candidates, key=lambda v: (v[0], v[1] != "clock_publication"),
                    )
                    owner = _candidate_owner(rule, step.status)
                    steps += 1
                    if steps > max_steps:
                        raise WindowFailedError("window exceeded step bound", owner)
                    if await _run_candidate(
                        driver, poller, clock, advance, at, rule,
                        poll_on_clock=_is_poller_tick(since, at, tick_seconds),
                        on_the_way=on_the_way,
                    ):
                        last_polled_tick = at
                    continue
                if clock() < until:
                    if on_the_way is not None:
                        await on_the_way(until)
                    advance(until, "window_end")
                    await _tick_observe(driver, clock)
                    if until == last_tick and last_polled_tick != until:
                        await poller.poll(unit)
                        last_polled_tick = until
                        await _drain_poller(driver, poller)
                        await _tick_observe(driver, clock)
                        continue
                if (review_step is not None and review_step[1] == "review_stranded"
                        and not goes_on):
                    raise EvidenceError("window ended with failed scheduled review")
                if proactive_due is not None and not goes_on:
                    raise EvidenceError("window ended with an unsettled due reminder")
                unclaimed_context = step.unclaimed_context
                break
    except TimeoutError:
        raise WindowFailedError("window exceeded wall-clock bound", owner) from None
    wakes = await _recorded_wakes(engine, unit, opening_passes, hist_id)
    if len(wakes) > max_wakes:
        raise EvidenceError("window exceeded wake count bound")
    _record_wakes(unit, wakes)
    return WindowRun(
        unit=unit, since=since, until=until, wakes=wakes,
        unclaimed_context=unclaimed_context,
    )


async def left_undone(
    driver: JourneyDriver, clock: SemanticClock, *, since: datetime, until: datetime,
) -> tuple[str, ...]:
    """What she owed by `until` and has not done, by the database and her own rules. `since` anchors
    the poller's grid. An item a closed pass left for the next is none, nor is a released plan that
    has since ended or rests until after `until`."""
    unit, poller = driver.subject.unit, driver.subject.deps.wake_poller
    last_tick = _last_poller_tick(since, until, driver.subject.cfg.cognition.tick_seconds)
    c = GRAPH_STIMULUS_CLAIM.c
    async with driver.engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            c.claimant, c.state, c.pass_id, c.graph_id, c.claimed).where(c.unit == unit))).all()
        due = (await _proactive_due(conn, unit, until)
               if driver.subject.cfg.heartbeat.enabled else [])
    closed = {row.pass_id for row in rows if row.state == "closed"}
    undone = {f"{row.claimant} {row.state}" for row in rows if row.claimant != "proactive"
              and row.state != "closed"
              and not (row.state == "released" and row.pass_id in closed)}
    undone |= {f"proactive {row.state}: {row.graph_id}, taken up {row.claimed.isoformat()}"
               for row in rows
               if row.claimant == "proactive" and row.state in ("claimed", "parked")}
    undone |= {f"proactive due: {plan}, since {at.isoformat()}"
               + (f", to be tried again {free.isoformat()}" if free > at else "")
               for plan, at, free in due if free <= until}
    step = await poller.next_window_step(unit, clock(), until, claim_until=last_tick)
    if step.status not in ("done", "stranded"):
        undone.add(f"wake {step.status}")
    review = await poller.next_review_step(unit, clock(), last_tick)
    if review is not None and review[1] == "review_stranded":
        undone.add("review released")
    return tuple(sorted(undone))


async def unit_room_scope(
    subject: Any,
) -> tuple[tuple[tuple[str, str], ...], frozenset[str]]:
    """Return `(rooms, direct_refs)` for `subject.unit` via `RetrievalAccess.unit_room_index`."""
    policy = subject.deps.config_reload.policy
    access = subject.deps.access
    lineage = LineagePolicy.from_policy(policy, access=access)
    retrieval = memory.wire.RetrievalAccess(access, lineage)
    unit_rooms, _keys, direct = await retrieval.unit_room_index(subject.unit)
    rooms = tuple(
        (room.platform, alias)
        for room in unit_rooms
        for alias in sorted(room.ids)
    )
    return rooms, direct


async def owning_wake_passes(
    engine: AsyncEngine, unit: str, graph_id: str, window_passes: tuple[str, ...],
) -> tuple[str, ...]:
    """Return closed wake passes from `window_passes` that claimed `graph_id`."""
    if not window_passes:
        return ()
    c = GRAPH_STIMULUS_CLAIM.c
    async with engine.connect() as conn:
        rows = await conn.scalars(
            sa.select(c.pass_id).distinct().where(
                c.unit == unit,
                c.claimant == "wake",
                c.state == "closed",
                c.graph_id == graph_id,
                c.pass_id.in_(list(window_passes)),
            ).order_by(c.pass_id),
        )
        return tuple(str(row) for row in rows)
