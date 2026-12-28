"""Run a bounded unit window through the real wake poller and Observe loop."""

from __future__ import annotations

import asyncio
import importlib
import itertools
from collections.abc import Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.graph_observe import graph_observe
from nora.app.review_pass import ReviewPass
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_RESTORE_REVOCATION,
    GRAPH_STIMULUS,
    INTENTION,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import (
    AssembledPass,
    PassScope,
    ReadingRoom,
    ReviewCursor,
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeOutcome,
    wire,
)
from nora.obs.metrics import Metrics
from nora.subject import window_run
from nora.subject.eval_evidence import EvidenceError
from nora.subject.obtain import moving_semantic_clock
from nora.subject.window_run import run_window
from nora.testing.room_slots import FakeRoomSlots
from tests.fakes import FakeClock, limits_end_once
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_standing_presentation_read import _standing, _time_trigger


class _ScriptedWakePass:
    """Returns declared outcomes in order while recording each claimed batch."""

    def __init__(self, outcomes: Sequence[WakeOutcome]) -> None:
        self._outcomes = list(outcomes)
        self.claimed: list[WakeClaim] = []

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        self.claimed.append(claimed)
        return self._outcomes.pop(0) if self._outcomes else WakeClosed()


def _driver(
    scenario: Any, clock: Any, runner: _ScriptedWakePass, *, config: CognitionConfig,
    review: Any = None, unit: str = UNIT,
) -> Any:
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy)
    claims = wire.wake_claims(scenario.engine, access, lineage)
    poller = WakePoller(
        claims, runner, Metrics(), clock, config=config, review=review,
    )
    observe = graph_observe(scenario.engine, clock, Metrics(), room_slots=FakeRoomSlots({}))
    deps = SimpleNamespace(
        wake_poller=poller,
        graph_observe=observe,
        proactive_poller=None,
    )
    cfg = SimpleNamespace(
        heartbeat=SimpleNamespace(enabled=False, tick_seconds=0.1),
        cognition=config,
    )
    subject = SimpleNamespace(unit=unit, deps=deps, cfg=cfg)
    return SimpleNamespace(
        subject=subject,
        engine=scenario.engine,
        _require_running=lambda: None,
    )


async def _create_intention(
    scenario: Any, gid: str, asserted_at: datetime, **times: datetime,
) -> None:
    row: dict[str, Any] = {
        "id": gid, "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal",
        "origin_room": ROOM, "owner": "generated-nora", "owed_to": PERSON,
        "form": "achieve", "done_when_form": "predicate", "done_when": {"kind": "x"},
        "asserted_at": asserted_at, "delivery_mode": "when_it_comes_up", **times,
    }
    await scenario.graph.create(INTENTION, row)


def _config(**overrides: Any) -> CognitionConfig:
    defaults: dict[str, Any] = {
        "tick_seconds": 0.05, "quiet_seconds": 60, "cue_quiet_seconds": 10,
        "batch_min": 1, "batch_max": 50, "max_age_seconds": 300,
        "cooldown_seconds": 120, "backoff_max_seconds": 600,
        "max_concurrent_sessions": 1, "session_timeout_seconds": 10,
    }
    defaults.update(overrides)
    return CognitionConfig(**defaults)


async def test_window_needing_two_wakes_records_two_and_rides_aggregate_crossing(scenario):
    since = AT
    until = AT + timedelta(minutes=20)
    t1 = AT + timedelta(minutes=1)
    t2 = AT + timedelta(minutes=10)
    await scenario.item("first", at=t1)
    await scenario.item("second", at=t2)
    await scenario.item("crossing", at=t1)
    stimuli = SqlGraphStimuli(scenario.engine)
    await stimuli.append(GraphStimulus(UNIT, "new_item", "first", t1, "messages", room=ROOM))
    await stimuli.append(
        GraphStimulus(UNIT, "aggregate_crossing", "crossing", t1, "presence_stays"),
    )
    await stimuli.append(GraphStimulus(UNIT, "new_item", "second", t2, "messages", room=ROOM))

    clock = moving_semantic_clock(since)
    advances: list[tuple[datetime, str]] = []

    def advance(at: datetime, rule: str) -> None:
        clock.advance_to(at)
        advances.append((at, rule))

    wake_pass = _ScriptedWakePass([WakeClosed(), WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=_config())
    result = await run_window(driver, clock, since=since, until=until, advance=advance)

    assert len(result.wakes) == 2
    assert [w.state for w in result.wakes] == ["closed", "closed"]
    # First wake claims `first` plus the riding `aggregate_crossing`; second claims `second`.
    assert [w.item_count for w in result.wakes] == [2, 1]
    assert result.unclaimed_context == 0
    assert clock() >= until
    assert any(rule == "settled" for _, rule in advances)


async def test_window_advances_to_poller_tick_grid_so_30s_after_admission_joins_and_70s_does_not(
    scenario,
):
    since = AT
    until = AT + timedelta(minutes=10)
    cfg = CognitionConfig(
        tick_seconds=60, quiet_seconds=60, cue_quiet_seconds=10,
        batch_min=1, batch_max=50, max_age_seconds=60,
        cooldown_seconds=60, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    # `first` at +10s becomes admissible at +70s (max_age=60s); next 60s tick is +120s.
    t_first = since + timedelta(seconds=10)
    admit = t_first + timedelta(seconds=60)
    t_joins = admit + timedelta(seconds=30)  # +100s <= +120s tick -> joins batch
    t_later = admit + timedelta(seconds=70)  # +140s > +120s tick -> next batch
    for gid, at in (("first", t_first), ("joins", t_joins), ("later", t_later)):
        await scenario.item(gid, at=at)
        await SqlGraphStimuli(scenario.engine).append(
            GraphStimulus(UNIT, "new_item", gid, at, "messages", room=ROOM),
        )

    clock = moving_semantic_clock(since)
    advances: list[tuple[datetime, str]] = []
    wake_pass = _ScriptedWakePass([WakeClosed(), WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=cfg)
    result = await run_window(
        driver, clock, since=since, until=until,
        advance=lambda at, rule: (clock.advance_to(at), advances.append((at, rule))),
    )

    assert len(result.wakes) == 2
    assert [w.item_count for w in result.wakes] == [2, 1]
    assert {s.graph_id for s in wake_pass.claimed[0].stimuli} == {"first", "joins"}
    assert {s.graph_id for s in wake_pass.claimed[1].stimuli} == {"later"}
    assert advances[0][0] == since + timedelta(seconds=120)


async def test_window_retries_released_claim_and_fails_on_parked(scenario):
    since = AT
    until = AT + timedelta(minutes=20)
    t1 = AT + timedelta(minutes=1)
    await scenario.item("retry-item", at=t1)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "retry-item", t1, "messages", room=ROOM),
    )

    clock = moving_semantic_clock(since)
    advances: list[tuple[datetime, str]] = []
    cfg = CognitionConfig(
        tick_seconds=0.05, quiet_seconds=60, cue_quiet_seconds=10,
        batch_min=1, batch_max=50, max_age_seconds=300,
        cooldown_seconds=10, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    wake_pass = _ScriptedWakePass([WakeFailed("error"), WakeFailed("error"), WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=cfg)
    result = await run_window(
        driver, clock, since=since, until=until,
        advance=lambda at, rule: (clock.advance_to(at), advances.append((at, rule))),
    )

    assert [w.state for w in result.wakes] == ["released", "released", "closed"]
    assert [w.item_count for w in result.wakes] == [1, 1, 1]
    assert any(rule == "backoff" for _, rule in advances)

    # Three consecutive failures park the claim and fail closed.
    t2 = AT + timedelta(minutes=21)
    await scenario.item("park-item", at=t2)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "park-item", t2, "messages", room=ROOM),
    )
    failing_pass = _ScriptedWakePass([
        WakeFailed("error"), WakeFailed("error"), WakeFailed("error"),
    ])
    driver2 = _driver(scenario, clock, failing_pass, config=_config())
    with pytest.raises(EvidenceError, match="parked"):
        await run_window(
            driver2, clock, since=until, until=until + timedelta(hours=1),
            advance=lambda at, _r: clock.advance_to(at),
        )


async def test_clock_only_window_publishes_and_runs_wake_without_message_target(scenario):
    since = AT
    review_at = AT + timedelta(minutes=5)
    until = AT + timedelta(minutes=15)
    await scenario.graph.create(INTENTION, {
        "id": "review-intent", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal",
        "origin_room": ROOM, "owner": "generated-nora", "owed_to": PERSON,
        "form": "achieve", "done_when_form": "predicate", "done_when": {"kind": "x"},
        "asserted_at": since, "delivery_mode": "when_it_comes_up",
        "review_time": review_at,
    })

    clock = moving_semantic_clock(since)
    advances: list[tuple[datetime, str]] = []
    wake_pass = _ScriptedWakePass([WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=_config(sweep_seconds=1))
    result = await run_window(
        driver, clock, since=since, until=until,
        advance=lambda at, rule: (clock.advance_to(at), advances.append((at, rule))),
    )

    assert len(result.wakes) == 1
    assert result.wakes[0].state == "closed"
    assert result.wakes[0].item_count == 1
    assert any(rule == "clock_publication" for _, rule in advances)
    assert wake_pass.claimed[0].stimuli[0].kind == "review_time"


async def test_window_overrunning_step_bound_fails_closed(scenario):
    since = AT
    until = AT + timedelta(minutes=10)
    t1 = AT + timedelta(minutes=1)
    await scenario.item("bound-item", at=t1)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "bound-item", t1, "messages", room=ROOM),
    )
    clock = moving_semantic_clock(since)
    driver = _driver(scenario, clock, _ScriptedWakePass([WakeClosed()]), config=_config())
    with pytest.raises(EvidenceError, match="bound"):
        await run_window(
            driver, clock, since=since, until=until,
            advance=lambda at, _r: clock.advance_to(at), max_steps=0,
        )


async def test_window_fails_closed_on_stranded_released_claim_but_allows_unclaimed_context(
    scenario,
):
    since = AT
    until = AT + timedelta(minutes=2)
    t1 = AT + timedelta(seconds=30)
    await scenario.item("waiting-item", at=t1)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "waiting-item", t1, "messages", room=ROOM),
    )

    # Fresh item below batch_min is legitimate unclaimed context (never claimed or released).
    cfg_waiting = CognitionConfig(
        tick_seconds=0.05, quiet_seconds=300, cue_quiet_seconds=10,
        batch_min=2, batch_max=50, max_age_seconds=600,
        cooldown_seconds=120, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    clock = moving_semantic_clock(since)
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=cfg_waiting)
    ok = await run_window(
        driver, clock, since=since, until=until, advance=lambda at, _r: clock.advance_to(at),
    )
    assert ok.wakes == ()
    assert ok.unclaimed_context == 1

    # A failed wake whose backoff expires after `until` is stranded work, not unclaimed context.
    clock2 = moving_semantic_clock(since)
    cfg_stranded = CognitionConfig(
        tick_seconds=0.05, quiet_seconds=10, cue_quiet_seconds=10,
        batch_min=1, batch_max=50, max_age_seconds=300,
        cooldown_seconds=300, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    driver2 = _driver(
        scenario, clock2, _ScriptedWakePass([WakeFailed("error")]), config=cfg_stranded,
    )
    with pytest.raises(EvidenceError, match=r"graph_stimulus_claim claimant=wake state=released"):
        await run_window(
            driver2, clock2, since=since, until=until,
            advance=lambda at, _r: clock2.advance_to(at),
        )


class _StubReviewRooms:
    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._retrieval = wire.RetrievalAccess(access, lineage)

    async def room_keys(self, unit: str) -> tuple[dict[str, str], frozenset[str]]:
        _, keys, direct = await self._retrieval.unit_room_index(unit)
        return keys, direct

    async def scope_for(self, unit: str, reading_room: str | None) -> tuple[PassScope, bool]:
        del reading_room
        return PassScope(unit, ReadingRoom("", "", whole_unit=True, expected_unit=unit)), False


class _GradingReviewAssembler:
    def __init__(self, scenario: Any, *, fail: bool = False) -> None:
        self._scenario = scenario
        self._fail = fail
        self.reviewed_at: list[datetime] = []

    async def assemble(self, pass_name, data, floor, scope, now):
        del pass_name, floor, scope
        self.reviewed_at.append(now)
        due = tuple((gid, AT) for gid in data.guesses)
        cursor = ReviewCursor((1, data.guesses[0])) if data.guesses else None
        return AssembledPass(
            "ok", (), frozenset(data.guesses), frozenset(),
            review_due=due, review_next=cursor,
        )


def _stub_review(kind: type[ReviewPass], scenario: Any, clock: Any) -> ReviewPass:
    """A review whose `kind` overrides `_judge`; every collaborator behind it is unused."""
    unused = SimpleNamespace()
    return kind(
        targets=wire.SqlReviewTargets(scenario.engine),
        rooms=_StubReviewRooms(IdentityAccess.for_files(scenario.persons, scenario.policy),
                               LineagePolicy.from_policy(scenario.policy)),
        assembler=_GradingReviewAssembler(scenario), surface=unused, admission=unused,
        agent=unused, instructions=unused, budget=unused, model="stub", revisions=dict,
        policy=scenario.policy, clock=clock,
    )


async def test_window_advances_to_due_guess_window_end_between_wakes(scenario):
    since = AT
    review_at = AT + timedelta(minutes=5)
    until = AT + timedelta(minutes=15)
    t1 = AT + timedelta(minutes=1)
    t2 = AT + timedelta(minutes=10)
    await scenario.item("first", at=t1)
    await scenario.item("second", at=t2)
    await scenario.claim(
        "due-guess", part="guess", prediction="Generated prediction",
        asserted_at=since, window_end=review_at,
    )
    stimuli = SqlGraphStimuli(scenario.engine)
    await stimuli.append(GraphStimulus(UNIT, "new_item", "first", t1, "messages", room=ROOM))
    await stimuli.append(GraphStimulus(UNIT, "new_item", "second", t2, "messages", room=ROOM))

    clock = moving_semantic_clock(since)
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy)
    assembler = _GradingReviewAssembler(scenario)

    class _RecordingReview(ReviewPass):
        async def _judge(self, scope, direct, assembled, now, handles, pass_id):
            del scope, direct, handles, pass_id
            for target, _rev in assembled.review_due:
                gid = f"grade-{target}"
                await scenario.claim(gid, part="grade", grade="confirmed", asserted_at=now)
                await write_edge(scenario, gid, target, "grades")
            return True

    review = _RecordingReview(
        targets=wire.SqlReviewTargets(scenario.engine),
        rooms=_StubReviewRooms(access, lineage),
        assembler=assembler,
        surface=SimpleNamespace(),
        admission=SimpleNamespace(),
        agent=SimpleNamespace(),
        instructions=SimpleNamespace(),
        budget=SimpleNamespace(),
        model="stub",
        revisions=dict,
        policy=scenario.policy,
        clock=clock,
    )
    advances: list[tuple[datetime, str]] = []
    wake_pass = _ScriptedWakePass([WakeClosed(), WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=_config(), review=review)
    result = await run_window(
        driver, clock, since=since, until=until,
        advance=lambda at, rule: (clock.advance_to(at), advances.append((at, rule))),
    )

    assert len(result.wakes) == 2
    assert len(assembler.reviewed_at) == 1
    assert review_at <= assembler.reviewed_at[0] < review_at + timedelta(seconds=1)
    assert (review_at, "review_due") in advances
    assert result.wakes[0].claimed_at < assembler.reviewed_at[0] < result.wakes[1].claimed_at


async def test_window_fails_closed_when_review_returns_without_admitting_grades(scenario):
    since = AT
    review_at = AT + timedelta(minutes=2)
    until = AT + timedelta(minutes=4)
    await scenario.claim(
        "ungraded-guess", part="guess", prediction="Generated prediction",
        asserted_at=since, window_end=review_at,
    )
    clock = moving_semantic_clock(since)
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy)

    class _NoAdmitReview(ReviewPass):
        async def _judge(self, scope, direct, assembled, now, handles, pass_id):
            del scope, direct, assembled, now, handles, pass_id
            return False

    review = _NoAdmitReview(
        targets=wire.SqlReviewTargets(scenario.engine),
        rooms=_StubReviewRooms(access, lineage),
        assembler=_GradingReviewAssembler(scenario),
        surface=SimpleNamespace(),
        admission=SimpleNamespace(),
        agent=SimpleNamespace(),
        instructions=SimpleNamespace(),
        budget=SimpleNamespace(),
        model="stub",
        revisions=dict,
        policy=scenario.policy,
        clock=clock,
    )
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=_config(), review=review)
    with pytest.raises(EvidenceError, match="failed scheduled review"):
        await run_window(
            driver, clock, since=since, until=until,
            advance=lambda at, _r: clock.advance_to(at),
        )


async def test_failed_review_survives_cooldown_poll_and_stays_stranded_at_until(scenario):
    since = AT
    review_at = AT + timedelta(minutes=2)
    wake_at = AT + timedelta(minutes=3)
    until = AT + timedelta(minutes=4)
    await scenario.claim(
        "stranded-guess", part="guess", prediction="Generated prediction",
        asserted_at=since, window_end=review_at,
    )
    await scenario.item("later-msg", at=wake_at)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "later-msg", wake_at, "messages", room=ROOM),
    )
    clock = moving_semantic_clock(since)

    class _NoAdmitReview(ReviewPass):
        async def _judge(self, scope, direct, assembled, now, handles, pass_id):
            del scope, direct, assembled, now, handles, pass_id
            return False

    review = _stub_review(_NoAdmitReview, scenario, clock)
    # A wake at `wake_at` polls ReviewPass again during cooldown; failure must stay stranded.
    driver = _driver(
        scenario, clock, _ScriptedWakePass([WakeClosed()]), config=_config(), review=review,
    )
    with pytest.raises(EvidenceError, match="failed scheduled review"):
        await run_window(
            driver, clock, since=since, until=until,
            advance=lambda at, _r: clock.advance_to(at),
        )
    # A cooldown poll changes nothing: the row is stranded until it is graded.
    mid = review_at + timedelta(seconds=30)
    review.poll(mid)
    await review.drain()
    step = await review.next_admission(UNIT, mid, until)
    assert step is not None and step[1] == "review_stranded"
    await scenario.claim("grade-done", part="grade", grade="confirmed", asserted_at=mid)
    await write_edge(scenario, "grade-done", "stranded-guess", "grades")
    review.poll(mid)
    await review.drain()
    assert await review.next_admission(UNIT, mid, until) is None


async def test_a_row_left_ungraded_ends_the_window_unfinished_after_its_other_work(scenario):
    until = AT + timedelta(minutes=5)
    wake_at = AT + timedelta(minutes=3)
    for name, minutes in (("left", 1), ("graded", 2)):
        await scenario.claim(name, part="guess", prediction="Generated prediction",
                             asserted_at=AT, window_end=AT + timedelta(minutes=minutes))
    await scenario.item("later-msg", at=wake_at)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "later-msg", wake_at, "messages", room=ROOM),
    )
    clock = moving_semantic_clock(AT)
    judged: list[str] = []

    class _GradesOne(ReviewPass):
        async def _judge(self, scope, direct, assembled, now, handles, pass_id):
            del scope, direct, handles, pass_id
            [target] = [row for row, _revision in assembled.review_due]
            judged.append(target)
            if target == "graded":
                await scenario.claim("grade", part="grade", grade="confirmed", asserted_at=now)
                await write_edge(scenario, "grade", target, "grades")
            return target == "graded"

    review = _stub_review(_GradesOne, scenario, clock)
    wake_pass = _ScriptedWakePass([WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=_config(), review=review)
    with pytest.raises(EvidenceError, match="failed scheduled review"):
        await run_window(
            driver, clock, since=AT, until=until,
            advance=lambda at, _r: clock.advance_to(at),
        )
    assert judged == ["left", "graded"]
    assert len(wake_pass.claimed) == 1
    assert clock() >= until


async def test_window_fails_closed_when_released_wake_retry_falls_past_last_grid_tick(scenario):
    # tick=60s, last_tick=+240s, until=+285s: claim fails at +60s, cooldown=200s -> retry at +260s,
    # whose next grid tick (+300s) is past until.
    since = AT
    until = since + timedelta(seconds=285)
    t_msg = since + timedelta(seconds=10)
    await scenario.item("stranded-grid-msg", at=t_msg)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "stranded-grid-msg", t_msg, "messages", room=ROOM),
    )
    cfg = CognitionConfig(
        tick_seconds=60, quiet_seconds=10, cue_quiet_seconds=10,
        batch_min=1, batch_max=50, max_age_seconds=300,
        cooldown_seconds=200, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    clock = moving_semantic_clock(since)
    driver = _driver(scenario, clock, _ScriptedWakePass([WakeFailed("error")]), config=cfg)
    with pytest.raises(EvidenceError, match="stranded released wake claim"):
        await run_window(
            driver, clock, since=since, until=until, advance=lambda at, _r: clock.advance_to(at),
        )


async def test_window_fails_closed_when_failed_review_retry_falls_past_last_grid_tick(scenario):
    # tick=120s, last_tick=+360s, until=+450s: guess due at +100s fails at +120s;
    # REVIEW_RETRY_SECONDS=300s -> retry at +420s -> next grid tick +480s > until.
    since = AT
    until = since + timedelta(seconds=450)
    await scenario.claim(
        "stranded-grid-guess", part="guess", prediction="Generated prediction",
        asserted_at=since, window_end=since + timedelta(seconds=100),
    )
    clock = moving_semantic_clock(since)
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy)

    class _NoAdmitReview(ReviewPass):
        async def _judge(self, scope, direct, assembled, now, handles, pass_id):
            del scope, direct, assembled, now, handles, pass_id
            return False

    review = _NoAdmitReview(
        targets=wire.SqlReviewTargets(scenario.engine),
        rooms=_StubReviewRooms(access, lineage),
        assembler=_GradingReviewAssembler(scenario),
        surface=SimpleNamespace(),
        admission=SimpleNamespace(),
        agent=SimpleNamespace(),
        instructions=SimpleNamespace(),
        budget=SimpleNamespace(),
        model="stub",
        revisions=dict,
        policy=scenario.policy,
        clock=clock,
    )
    cfg = CognitionConfig(
        tick_seconds=120, quiet_seconds=60, cue_quiet_seconds=10,
        batch_min=1, batch_max=50, max_age_seconds=300,
        cooldown_seconds=120, backoff_max_seconds=600,
        max_concurrent_sessions=1, session_timeout_seconds=10,
    )
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=cfg, review=review)
    with pytest.raises(EvidenceError, match="failed scheduled review"):
        await run_window(
            driver, clock, since=since, until=until, advance=lambda at, _r: clock.advance_to(at),
        )


async def test_clock_publication_publishes_without_claiming_off_grid(scenario):
    # tick=120s (last_tick=+240s), Observe 1-min tick publishes a deadline at +300s, until=+330s.
    since = AT
    due_at = since + timedelta(seconds=300)
    until = since + timedelta(seconds=330)
    await _create_intention(scenario, "offgrid-deadline-intent", since, deadline=due_at)
    cfg = _config(
        tick_seconds=120, quiet_seconds=1, cue_quiet_seconds=1,
        max_age_seconds=1, cooldown_seconds=60,
    )
    clock = moving_semantic_clock(since)
    advances: list[tuple[datetime, str]] = []
    wake_pass = _ScriptedWakePass([WakeClosed()])
    driver = _driver(scenario, clock, wake_pass, config=cfg)
    result = await run_window(
        driver, clock, since=since, until=until,
        advance=lambda at, rule: (clock.advance_to(at), advances.append((at, rule))),
    )

    assert (due_at, "clock_publication") in advances
    assert result.wakes == ()
    assert wake_pass.claimed == []
    assert result.unclaimed_context == 2  # the deadline and the outcome it settled
    async with scenario.engine.connect() as conn:
        published = await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.unit == UNIT, GRAPH_STIMULUS.c.kind == "deadline",
            GRAPH_STIMULUS.c.graph_id == "offgrid-deadline-intent",
        ))
    assert published == 1

    # Extending the window to the next 120s grid tick (+360s) claims it on-grid at +360s.
    clock2 = moving_semantic_clock(since)
    driver2 = _driver(scenario, clock2, _ScriptedWakePass([WakeClosed()]), config=cfg)
    result2 = await run_window(
        driver2, clock2, since=since, until=since + timedelta(seconds=360),
        advance=lambda at, _r: clock2.advance_to(at),
    )
    assert len(result2.wakes) == 1
    assert since + timedelta(seconds=360) <= result2.wakes[0].claimed_at < since + timedelta(
        seconds=361,
    )


async def test_clock_publication_on_grid_tick_polls_immediately_including_at_window_end(scenario):
    # tick=60s: deadline at +300s lands on a grid tick -> published and claimed at +300s
    # (not deferred to +360s), both when until=+600s and when until=+300s.
    since = AT
    due_at = since + timedelta(seconds=300)
    await _create_intention(scenario, "ongrid-deadline-intent", since, deadline=due_at)
    cfg = _config(tick_seconds=60, cooldown_seconds=60)
    clock = moving_semantic_clock(since)
    driver = _driver(scenario, clock, _ScriptedWakePass([WakeClosed()]), config=cfg)
    result = await run_window(
        driver, clock, since=since, until=since + timedelta(seconds=600),
        advance=lambda at, _r: clock.advance_to(at),
    )
    assert len(result.wakes) == 1
    assert due_at <= result.wakes[0].claimed_at < due_at + timedelta(seconds=1)
    assert result.unclaimed_context == 0

    # Same on-grid publication at +300s when until == +300s must still be claimed at +300s.
    since2 = since + timedelta(minutes=20)
    due_at2 = since2 + timedelta(seconds=300)
    await _create_intention(scenario, "ongrid-end-intent", since2, deadline=due_at2)
    clock2 = moving_semantic_clock(since2)
    driver2 = _driver(scenario, clock2, _ScriptedWakePass([WakeClosed()]), config=cfg)
    result2 = await run_window(
        driver2, clock2, since=since2, until=due_at2,
        advance=lambda at, _r: clock2.advance_to(at),
    )
    assert len(result2.wakes) == 1
    assert due_at2 <= result2.wakes[0].claimed_at < due_at2 + timedelta(seconds=1)
    assert result2.unclaimed_context == 0


async def test_unclaimed_context_reuses_wake_availability_and_excludes_revoked_and_intention_due(
    scenario,
):
    since = AT
    after_last_tick = since + timedelta(seconds=70)
    await scenario.item("live-tail", at=after_last_tick)
    await scenario.item("revoked-tail", at=after_last_tick)
    await _create_intention(scenario, "due-tail", since)
    stimuli = SqlGraphStimuli(scenario.engine)
    await stimuli.append(
        GraphStimulus(UNIT, "new_item", "live-tail", after_last_tick, "messages", room=ROOM),
    )
    await stimuli.append(
        GraphStimulus(UNIT, "new_item", "revoked-tail", after_last_tick, "messages", room=ROOM),
    )
    await stimuli.append(
        GraphStimulus(UNIT, "intention_due", "due-tail", after_last_tick, "intention", room=ROOM),
    )
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="graph", key_value="revoked-tail",
        ))
    clock = moving_semantic_clock(since)
    driver = _driver(
        scenario, clock, _ScriptedWakePass([]), config=_config(tick_seconds=60, quiet_seconds=10),
    )
    result = await run_window(
        driver, clock, since=since, until=since + timedelta(seconds=90),
        advance=lambda at, _r: clock.advance_to(at),
    )
    assert result.wakes == ()
    assert result.unclaimed_context == 1


async def test_window_timeout_names_the_other_pollers_claim(scenario, monkeypatch):
    began, release = asyncio.Event(), asyncio.Event()

    class BlockedWake(_ScriptedWakePass):
        async def run(self, claimed):
            began.set()
            await release.wait()
            return WakeClosed()

    clock = moving_semantic_clock(AT + timedelta(minutes=2))
    await scenario.item("busy", at=AT)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "busy", AT, "messages", room=ROOM))
    other = _driver(scenario, clock, BlockedWake([]), config=_config()).subject.deps.wake_poller
    driver = _driver(scenario, clock, _ScriptedWakePass([]), config=_config())
    again, looks = asyncio.Event(), itertools.count()  # it has found the claim when it looks again
    limits_end_once(monkeypatch, window_run, again)
    await other.poll(UNIT)
    try:
        await asyncio.wait_for(began.wait(), 60)
        with pytest.raises(EvidenceError, match="graph_stimulus_claim claimant=wake state=claimed"):
            await run_window(
                driver, clock, since=AT, until=AT + timedelta(minutes=5),
                advance=lambda at, _: clock.advance_to(at), timeout_seconds=60,
                stop=lambda: next(looks) and again.set(),
            )
    finally:
        release.set()
        await other.drain()


@pytest.mark.parametrize("seconds", [30, 119, 131, 187, 212])
async def test_window_latency_cannot_publish_the_next_occurrence(scenario, monkeypatch, seconds):
    elapsed = FakeClock()
    monkeypatch.setattr(importlib.import_module("nora.subject.obtain"), "monotonic", elapsed)
    since = AT.replace(hour=21, minute=5)
    wake = since + timedelta(minutes=2)
    until = since + timedelta(minutes=4)
    due = since + timedelta(minutes=5)
    clock = moving_semantic_clock(since)
    arrived = wake - timedelta(seconds=61)
    await scenario.item("input", at=arrived)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "input", arrived, "messages", room=ROOM),
    )

    class SlowPass(_ScriptedWakePass):
        async def run(self, claimed):
            # Same model proposal and successful tool write, varying only latency.
            elapsed.advance(seconds)
            await intention(scenario, "promise", trigger=_time_trigger(due),
                            delivery_mode="choose_moment", asserted_at=clock())
            return await super().run(claimed)

    driver = _driver(scenario, clock, SlowPass([WakeClosed()]), config=_config(tick_seconds=60))
    result = await run_window(
        driver, clock, since=since, until=until, advance=lambda at, _: clock.advance_to(at),
    )

    async def called_state():
        entry, = (await _standing(scenario, "promise", now=due + timedelta(minutes=4))).open
        return entry.row.close_when["published_occurrences"], entry.due

    assert [(w.claimed_at, w.state) for w in result.wakes] == [(wake, "closed")]
    assert await called_state() == (0, True)
    assert clock() == until
    async with scenario.engine.connect() as conn:
        written = await conn.scalar(sa.select(INTENTION.c.asserted_at).where(
            INTENTION.c.unit == UNIT, INTENTION.c.id == "promise",
        ))
    assert written == wake
    await run_window(
        driver, clock, since=until, until=due, advance=lambda at, _: clock.advance_to(at),
    )
    assert await called_state() == (1, False)
