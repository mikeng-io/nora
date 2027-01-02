"""Decide which source starts a wake, when, and what each one may spend."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.domain.graph_stimuli import DEFAULT_EMISSION, EmissionPolicy, GraphStimulus
from nora.memory.adapters.retrieval_load import _ROLE
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.wake import (
    RuleTriggers,
    SourceWakeRule,
    WakeDecision,
    WakeHistory,
    WakePolicy,
    claim_batch,
    decide_wake,
    next_wake,
)

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
TICK = timedelta(microseconds=1)
GAME = SourceWakeRule("ordinary", quiet_seconds=900, batch_min=1)
CHAT = SourceWakeRule(quiet_seconds=60, batch_min=1)
POLICY = WakePolicy(
    quiet_seconds=60, cue_quiet_seconds=5, batch_max=3, max_age_seconds=3600,
    cooldown_seconds=0, max_concurrent_sessions=2, backoff_max_seconds=15, batch_min=10,
    source_rules={"messages": CHAT, "activity_event": GAME}, zone=UTC,
)


def arrival(source, age, *, kind="new_item", name=None, **fields):
    at = NOW - timedelta(seconds=age)
    return GraphStimulus("unit", kind, name or f"{source}-{age}", at, source, **fields)


def decide(stimuli, policy=POLICY, history=None, now=NOW, room=None):
    return decide_wake(stimuli, history or WakeHistory(), now, policy, attempts=0, room=room)


def spent(rule, *, age, closed=1, day=date(2026, 11, 20), room=None):
    return WakeHistory(triggers={
        (room, rule): RuleTriggers(NOW - timedelta(seconds=age), {day: closed}),
    })


@pytest.mark.parametrize(("platform", "event_kind", "rule"), [
    ("steam", "session_ended", "activity_event:steam:session_ended"),
    ("steam", "milestone", "activity_event:steam"),
    ("discord", "session_ended", "activity_event"),
    (None, "session_ended", "activity_event"),
])
def test_the_longest_configured_prefix_is_the_rule(platform, event_kind, rule):
    policy = replace(POLICY, source_rules=dict.fromkeys(
        ("activity_event", "activity_event:steam", "activity_event:steam:session_ended"), GAME,
    ))
    assert policy.rule_for("activity_event", platform, event_kind)[0] == rule
    assert policy.rule_for("messages", platform, event_kind)[0] == "default"


def test_a_slow_source_neither_delays_chat_nor_wakes_with_it():
    """The game is still inside its window, and would restart a shared one."""
    chat, game = arrival("messages", 61), arrival("activity_event", 1)
    assert decide((chat, game)) == WakeDecision("settled", trigger_rule="messages")
    assert decide((game,)).brake == "waiting"
    assert next_wake(((game, 0),), WakeHistory(), NOW, POLICY, target=None) == (
        game.eligible_at + timedelta(seconds=900) + TICK, "settled")


def test_an_unset_window_takes_the_units():
    policy = replace(POLICY, source_rules={"messages": SourceWakeRule(batch_min=1)})
    assert decide((arrival("messages", 60),), policy).brake == "waiting"
    assert decide((arrival("messages", 61),), policy).reason == "settled"


@pytest.mark.parametrize(("stimuli", "reason", "rule"), [
    # The oldest ready group loses to a clock, and a clock to a cue.
    ((("activity_event", 5000, "new_item"), ("clock", 0, "deadline"),
      ("messages", 6, "strong_cue")), "strong_cue", "messages"),
    ((("activity_event", 5000, "new_item"), ("clock", 0, "deadline")), "clock", "default"),
    # The game became ready at -100 s, the chat at -440 s.
    ((("activity_event", 1000, "new_item"), ("messages", 500, "new_item")),
     "settled", "messages"),
    # Both became ready at -100 s: the name decides.
    ((("messages", 160, "new_item"), ("activity_event", 1000, "new_item")),
     "settled", "activity_event"),
])
def test_groups_ready_together_name_one_trigger(stimuli, reason, rule):
    batch = tuple(arrival(source, age, kind=kind) for source, age, kind in stimuli)
    for order in (batch, batch[::-1]):
        decision = decide(order)
        assert (decision.reason, decision.trigger_rule) == (reason, rule)


def test_the_unit_brakes_win_before_any_source_rule():
    cue = (arrival("messages", 500, kind="strong_cue"),)
    for brake, history, policy in (
        ("single_flight", WakeHistory(unit_in_flight=True), POLICY),
        ("concurrency", WakeHistory(in_flight=2), POLICY),
        ("cooldown", WakeHistory(latest_settled=NOW), replace(POLICY, cooldown_seconds=1)),
    ):
        assert decide(cue, policy, history) == WakeDecision(brake=brake)


def test_a_cooling_source_resumes_at_its_expiry_with_no_new_arrival():
    policy = replace(POLICY, source_rules={
        **POLICY.source_rules, "activity_event": replace(GAME, source_cooldown_seconds=7200),
    })
    game = arrival("activity_event", 3000)
    history = spent("activity_event", age=3600)
    resumes = NOW + timedelta(seconds=3600)
    held = (("activity_event", "source_cooldown"),)
    assert decide((game,), policy, history) == WakeDecision(
        brake="source_cooldown", source_brakes=held)
    assert decide((game,), policy, history, resumes - TICK).reason is None
    assert decide((game,), policy, history, resumes).reason == "settled"
    assert next_wake(((game, 0),), history, NOW, policy, target=None) == (
        resumes, "source_cooldown")
    # Chat is not held by it, and the game rides.
    chat = arrival("messages", 61)
    assert decide((game, chat), policy, history) == WakeDecision(
        "settled", trigger_rule="messages", source_brakes=held)
    assert claim_batch((game, chat), policy, "messages") == (game, chat)


def test_a_capped_source_resumes_at_the_units_midnight_with_no_new_arrival():
    """20:00 in Hong Kong: the cap resets four hours on, not at UTC midnight."""
    policy = replace(POLICY, zone=ZoneInfo("Asia/Hong_Kong"), source_rules={
        "activity_event": replace(GAME, daily_wake_cap=2),
    })
    game = arrival("activity_event", 3000)
    midnight = datetime(2026, 11, 20, 16, tzinfo=UTC)
    assert decide((game,), policy, spent("activity_event", age=7200)).reason == "settled"
    capped = spent("activity_event", age=7200, closed=2)
    assert decide((game,), policy, capped).brake == "daily_wake_cap"
    assert decide((game,), policy, capped, midnight - TICK).brake == "daily_wake_cap"
    assert decide((game,), policy, capped, midnight).reason == "settled"
    assert next_wake(((game, 0),), capped, NOW, policy, target=None) == (
        midnight, "daily_wake_cap")


def test_midnight_is_found_across_a_clock_change():
    """New York leaves daylight time on 1 November: that local day is 25 hours long."""
    policy = replace(POLICY, zone=ZoneInfo("America/New_York"), source_rules={
        "activity_event": replace(GAME, daily_wake_cap=1),
    })
    noon = datetime(2026, 11, 1, 17, tzinfo=UTC)
    game = GraphStimulus("unit", "new_item", "game", noon - timedelta(hours=1), "activity_event")
    history = WakeHistory(triggers={
        (None, "activity_event"): RuleTriggers(noon, {date(2026, 11, 1): 1}),
    })
    assert next_wake(((game, 0),), history, noon, policy, target=None) == (
        datetime(2026, 11, 2, 5, tzinfo=UTC), "daily_wake_cap")


def test_a_direct_room_spends_apart_from_its_unit():
    policy = replace(POLICY, source_rules={"messages": replace(CHAT, daily_wake_cap=1)})
    chat = (arrival("messages", 500),)
    history = spent("messages", age=600, room="signal:direct")
    assert decide(chat, policy, history).reason == "settled"
    assert decide(chat, policy, history, room="signal:direct").brake == "daily_wake_cap"


def test_a_backlog_that_only_rides_never_crowds_out_the_trigger():
    policy = replace(POLICY, source_rules={
        **POLICY.source_rules, "activity_event": SourceWakeRule("ride_along"),
    })
    backlog = tuple(arrival("activity_event", 900 - n) for n in range(POLICY.batch_max))
    chat = arrival("messages", 61)
    waiting = (*backlog, chat)
    assert decide(backlog, policy) == WakeDecision(brake="empty")
    decision = decide(waiting, policy)
    assert claim_batch(waiting, policy, decision.trigger_rule) == (*backlog[:2], chat)
    pending = tuple((s, 0) for s in waiting)
    assert next_wake(pending, WakeHistory(), NOW, policy, target=chat.graph_id) == (NOW, "settled")


def test_an_aggregate_crossing_rides_under_every_rule():
    crossing = arrival("presence_stays", 90_000, kind="aggregate_crossing")
    for rules in ({}, {"aggregate_crossing": CHAT}, {"presence_stays": CHAT}):
        policy = replace(POLICY, source_rules=rules)
        assert decide((crossing,), policy) == WakeDecision(brake="empty")
        assert next_wake(((crossing, 0),), WakeHistory(), NOW, policy, target=None) is None


def test_a_passive_feed_is_never_urgent_beside_chat_under_the_same_rule():
    """Both fall to the default rule, whose other members may be urgent."""
    policy = replace(POLICY, source_rules={})
    feed = arrival("social_item", 6, kind="strong_cue", cues=("self_reference",))
    chat = arrival("messages", 7)
    assert decide((chat, feed), policy).brake == "waiting"
    assert decide((arrival("messages", 7, kind="strong_cue"), feed), policy).reason == "strong_cue"


def test_a_passive_feed_is_never_urgent():
    cue = {"kind": "strong_cue", "cues": ("self_reference",)}
    assert decide((arrival("messages", 6, **cue),)).reason == "strong_cue"
    for rules in ({}, {"social_item": CHAT}):
        policy = replace(POLICY, source_rules=rules)
        assert decide((arrival("social_item", 6, **cue),), policy).brake == "waiting"


def test_a_failed_ride_along_never_backs_the_unit_off():
    history = WakeHistory(latest_settled=NOW)
    crossing = arrival("presence_stays", 500, kind="aggregate_crossing")
    policy = replace(POLICY, cooldown_seconds=5)
    assert policy.attempts([(crossing, 2), (arrival("messages", 61), 0)]) == 0
    assert policy.attempts([(crossing, 0), (arrival("messages", 61), 2)]) == 2
    at, _ = next_wake(((crossing, 2), (arrival("messages", 61), 0)), history, NOW, policy,
                      target=None)
    assert at == NOW + timedelta(seconds=5)


def test_every_item_source_keeps_its_disposition_and_a_new_one_only_records():
    silent = {"nora_act", "nora_act_outcome", "nora_pass_output", "computer_events",
              "tool_call_log", "intention_stop", "social_poll"}
    emission = EmissionPolicy()
    assert {s for s in ITEM_SOURCES if not emission.stimulates(s)} == silent
    assert emission.disposition("undeclared_source", "steam", "session_ended") == "record_only"
    assert emission.disposition("activity_event", "steam", "session_ended", urgent=True) == (
        "ordinary"
    )
    assert emission.disposition("messages", urgent=True) == "urgent"
    assert emission.disposition("social_item", urgent=True) == "ordinary"


def test_a_declared_event_kind_takes_its_platforms_table_first():
    emission = EmissionPolicy({
        "activity_event": {"session_ended": "ordinary", "availability_change": "ignore"},
        "activity_event:spotify": {"session_ended": "ride_along"},
        "messages": {"edited": "ignore"},
    })
    assert emission.disposition("activity_event", "steam", "session_ended", urgent=True) == (
        "ordinary"
    )
    assert emission.disposition("activity_event", "spotify", "session_ended") == "ride_along"
    assert emission.disposition("activity_event", "spotify", "availability_change") == "ignore"
    assert emission.disposition("messages", event_kind="edited") == "ordinary"
    policy = replace(POLICY, emission=emission)
    ended = arrival("activity_event", 90_000, platform="spotify", event_kind="session_ended")
    assert policy.rides(ended)
    assert not policy.rides(replace(ended, platform="steam"))


@pytest.mark.parametrize("disposition", ["record_only", "ignore"])
def test_a_stimulus_the_policy_now_withholds_neither_starts_nor_joins_a_wake(disposition):
    policy = replace(POLICY, emission=EmissionPolicy({
        "social_item:instagram": {"story_frame": disposition}, "messages": {"sent": disposition},
    }))
    story = arrival("social_item", 5000, platform="instagram", event_kind="story_frame")
    chat = arrival("messages", 61, event_kind="sent")
    assert decide((story,), policy) == WakeDecision(brake="empty")
    assert next_wake(((story, 2),), WakeHistory(), NOW, policy, target=None) is None
    assert policy.attempts([(story, 2)]) == 0
    # A person's own words ignore the rule, and the story does not ride with them.
    assert decide((story, chat), policy).trigger_rule == "messages"
    assert claim_batch((story, chat), policy, "messages") == (chat,)
    pending = ((story, 0), (chat, 0))
    assert next_wake(pending, WakeHistory(), NOW, policy, target=chat.graph_id) == (NOW, "settled")
    assert next_wake(pending, WakeHistory(), NOW, policy, target=story.graph_id) is None


def test_a_stimulus_that_names_no_event_kind_wakes_unless_its_source_is_declared_silent():
    """Internal sources are undeclared, which silences intake, not what Nora raised herself."""
    policy = replace(POLICY, source_rules={}, batch_min=1)
    check = arrival("social_poll", 5000, platform="instagram")
    assert decide((check,), policy) == WakeDecision(brake="empty")
    assert next_wake(((check, 0),), WakeHistory(), NOW, policy, target=None) is None
    declared = [(source, "new_item") for source, default in DEFAULT_EMISSION.items()
                if default == "ordinary"]
    for source, kind in (("nora_act_outcome", "failed_act"), ("verify", "verdict"),
                         ("clock", "deadline"), *declared):
        stimulus = arrival(source, 5000, kind=kind)
        assert claim_batch((check, stimulus), policy, "default") == (stimulus,)
        assert decide((stimulus,), policy).reason is not None
        assert claim_batch((stimulus,), policy, "default") == (stimulus,)


def test_every_item_source_names_the_role_of_the_people_it_is_about():
    """A row whose people have no role cannot be shown, and stops the read it is part of."""
    assert {
        (source, column) for source, spec in ITEM_SOURCES.items()
        for column in spec.identity_columns if column not in _ROLE
    } == set()
