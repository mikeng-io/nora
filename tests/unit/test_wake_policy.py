"""Decide wake admission from graph stimuli, claim history and time."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nora.domain.graph_stimuli import GraphStimulus
from nora.memory.domain.wake import (
    WakeDecision,
    WakeHistory,
    WakePolicy,
    claim_batch,
    decide_wake,
    next_wake,
)

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
POLICY = WakePolicy(
    quiet_seconds=60, cue_quiet_seconds=5, batch_max=3, max_age_seconds=120,
    cooldown_seconds=10, max_concurrent_sessions=2, backoff_max_seconds=15, zone=UTC,
)


def signals(*kinds_and_ages):
    return tuple(
        GraphStimulus("unit", kind, f"item-{index}", NOW - timedelta(seconds=age), "fixture")
        for index, (kind, age) in enumerate(kinds_and_ages)
    )


@pytest.mark.parametrize(("reason", "stimuli"), [
    ("settled", (("new_item", 61),)),
    ("strong_cue", (("strong_cue", 6),)),
    ("batch", (("new_item", 0), ("verdict", 0), ("dependency", 0))),
    ("max_age", (("new_item", 121), ("new_item", 0))),
    ("clock", (("review_time", 86_401),)),
    ("clock", (("valid_to", 86_401),)),
    ("clock", (("deadline", 0),)),
])
def test_each_wake_reason_decides_alone(reason, stimuli):
    assert decide_wake(signals(*stimuli), WakeHistory(), NOW, POLICY,
                       attempts=0) == WakeDecision(reason=reason)


@pytest.mark.parametrize(("brake", "history", "stimuli", "attempts"), [
    ("empty", WakeHistory(), (), 0),
    ("single_flight", WakeHistory(unit_in_flight=True), (("deadline", 0),), 0),
    ("concurrency", WakeHistory(in_flight=2), (("deadline", 0),), 0),
    ("cooldown", WakeHistory(latest_settled=NOW), (("deadline", 0),), 0),
    ("backoff", WakeHistory(latest_settled=NOW - timedelta(seconds=14)), (("deadline", 0),), 2),
])
def test_each_wake_brake_decides_alone(brake, history, stimuli, attempts):
    assert decide_wake(signals(*stimuli), history, NOW, POLICY,
                       attempts=attempts) == WakeDecision(brake=brake)


def test_failure_backoff_is_capped():
    history = WakeHistory(latest_settled=NOW - timedelta(seconds=15))
    assert decide_wake(signals(("deadline", 0)), history, NOW, POLICY,
                       attempts=2) == WakeDecision(reason="clock")


def test_a_new_strong_cue_waits_out_cooldown_after_a_closed_wake():
    history = WakeHistory(latest_claim=NOW, latest_closed_claim=NOW, latest_settled=NOW)
    cue, = signals(("strong_cue", -1))
    ready = cue.eligible_at + timedelta(seconds=POLICY.cue_quiet_seconds)
    end = NOW + timedelta(seconds=POLICY.cooldown_seconds)
    assert decide_wake((cue,), history, ready, POLICY, attempts=0).brake == "cooldown"
    before = end - timedelta(microseconds=1)
    assert decide_wake((cue,), history, before, POLICY, attempts=0).brake == "cooldown"
    assert decide_wake((cue,), history, end, POLICY, attempts=0).reason == "strong_cue"
    assert next_wake(((cue, 0),), history, NOW, POLICY, target=cue.graph_id) == (end, "cooldown")


def test_a_strong_cue_after_cooldown_wakes_at_the_cue_quiet_time():
    history = WakeHistory(latest_claim=NOW, latest_closed_claim=NOW, latest_settled=NOW)
    cue, = signals(("strong_cue", -11))
    ready = cue.eligible_at + timedelta(seconds=POLICY.cue_quiet_seconds)
    before = ready - timedelta(microseconds=1)
    assert decide_wake((cue,), history, before, POLICY, attempts=0).brake == "waiting"
    assert decide_wake((cue,), history, ready, POLICY, attempts=0).reason == "strong_cue"
    assert next_wake(((cue, 0),), history, NOW, POLICY, target=cue.graph_id) == (
        ready, "strong_cue",
    )


def test_a_failed_wake_starts_cooldown():
    history = WakeHistory(latest_claim=NOW, latest_settled=NOW)
    assert decide_wake(signals(("deadline", 0)), history, NOW, POLICY,
                       attempts=1) == WakeDecision(brake="cooldown")


def test_verdict_and_dependency_wait_for_ordinary_reasons():
    for kind in ("verdict", "dependency"):
        assert decide_wake(signals((kind, 0)), WakeHistory(), NOW, POLICY,
                           attempts=0) == WakeDecision(brake="waiting")
        assert decide_wake(signals((kind, 61)), WakeHistory(), NOW, POLICY,
                           attempts=0) == WakeDecision(reason="settled")


def test_next_wake_counts_future_stimuli_when_they_become_eligible():
    first, target = signals(("new_item", 59), ("new_item", -1))
    pending = ((first, 0), (target, 0))
    assert next_wake(pending, WakeHistory(), NOW, POLICY, target=target.graph_id) == (
        NOW + timedelta(seconds=61, microseconds=1), "settled")


def test_next_wake_holds_a_waiting_cue_for_both_cooldown_and_backoff():
    cue, = signals(("strong_cue", 4))
    history = WakeHistory(latest_claim=NOW, latest_closed_claim=NOW, latest_settled=NOW)
    assert next_wake(((cue, 0),), history, NOW, POLICY, target=cue.graph_id) == (
        NOW + timedelta(seconds=10), "cooldown",
    )
    assert next_wake(((cue, 2),), history, NOW, POLICY, target=cue.graph_id) == (
        NOW + timedelta(seconds=15), "backoff",
    )


def test_too_few_items_wait_for_more_a_cue_or_the_sweep():
    policy = replace(POLICY, batch_min=2, sweep_seconds=600)
    one_quiet = signals(("new_item", 300))
    assert decide_wake(one_quiet, WakeHistory(), NOW, policy, attempts=0).reason is None
    assert decide_wake(signals(("new_item", 300), ("new_item", 61)), WakeHistory(), NOW,
                       policy, attempts=0) == WakeDecision(reason="settled")
    assert decide_wake(signals(("strong_cue", 6)), WakeHistory(), NOW, policy,
                       attempts=0) == WakeDecision(reason="strong_cue")
    assert decide_wake(signals(("new_item", 601)), WakeHistory(), NOW, policy,
                       attempts=0) == WakeDecision(reason="settled")
    assert next_wake([(one_quiet[0], 0)], WakeHistory(), NOW, policy, target=None)[0] \
        == one_quiet[0].eligible_at + timedelta(seconds=600, microseconds=1)


@pytest.mark.parametrize("kind", ["review_time", "valid_to"])
def test_a_due_look_joins_the_next_wake_and_starts_one_only_after_the_sweep(kind):
    policy = replace(POLICY, batch_min=2, sweep_seconds=600)
    looks = signals((kind, 300), (kind, 200), (kind, 100))  # past batch_min and batch_max
    alone = (looks[0].eligible_at + timedelta(seconds=600, microseconds=1), "clock")
    assert decide_wake(looks, WakeHistory(), NOW, policy, attempts=0).brake == "waiting"
    assert next_wake([(s, 0) for s in looks], WakeHistory(), NOW, policy, target=None) == alone
    # One new item is still too few, and a deadline still starts a wake at once, carrying them.
    item, = signals(("new_item", 61))
    assert decide_wake((*looks, item), WakeHistory(), NOW, policy, attempts=0).reason is None
    due, = signals(("deadline", 0))
    assert decide_wake((*looks, due), WakeHistory(), NOW, policy, attempts=0).reason == "clock"
    # They are older, yet a full batch keeps the deadline that started it.
    assert claim_batch((*looks, due), policy, "default") == (*looks[:2], due)


def test_live_config_waits_for_ten_items_or_a_day():
    from nora.app.wake_poller import wake_policy
    from nora.config import CognitionConfig

    policy = wake_policy(CognitionConfig())
    assert (policy.batch_min, policy.sweep_seconds) == (10, 86_400.0)


def test_only_urgent_leftovers_take_the_cue_clock():
    ordinary, = signals(("leftovers", 0))
    urgent = replace(ordinary, cues=("unresolved",))
    history = WakeHistory()
    ready = NOW + timedelta(seconds=POLICY.cue_quiet_seconds)
    assert decide_wake([ordinary], history, ready, POLICY, attempts=0).brake == "waiting"
    assert decide_wake([urgent], history, ready, POLICY, attempts=0).reason == "strong_cue"
    assert next_wake([(urgent, 0)], history, NOW, POLICY, target=None) == (ready, "strong_cue")
