"""Which of several ready groups started the wake, and a forecast equal to the live decision."""

import random
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from nora.domain.graph_stimuli import GraphStimulus
from nora.memory.domain import wake
from nora.memory.domain.wake import (
    RuleTriggers,
    SourceWakeRule,
    WakeHistory,
    WakePolicy,
    claim_batch,
    decide_wake,
    next_wake,
)

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
TICK = timedelta(microseconds=1)
CHAT = SourceWakeRule(quiet_seconds=60, batch_min=1)
GAME = SourceWakeRule("ordinary", quiet_seconds=900, batch_min=1)
POLICY = WakePolicy(
    quiet_seconds=60, cue_quiet_seconds=5, batch_max=3, max_age_seconds=3600,
    cooldown_seconds=0, max_concurrent_sessions=2, backoff_max_seconds=15, batch_min=10,
    source_rules={"messages": CHAT, "activity_event": GAME}, zone=UTC,
)


def arrival(source, at, *, kind="new_item"):
    return GraphStimulus("unit", kind, f"{source}-{at.isoformat()}", at, source)


def winner(stimuli, policy, history, now=NOW):
    """The decision in either arrival order, which must agree."""
    first, second = (
        decide_wake(order, history, now, policy, attempts=0) for order in (stimuli, stimuli[::-1])
    )
    assert first == second
    return first.reason, first.trigger_rule


def settled_at(source, instant, rule):
    """A lone arrival whose quiet window ends exactly at `instant`."""
    return arrival(source, instant - timedelta(seconds=rule.quiet_seconds) - TICK)


@pytest.mark.parametrize(("chat_ready", "rule"), [
    (-TICK, "messages"),
    (timedelta(0), "activity_event"),  # a tie goes to the name
    (TICK, "activity_event"),
])
def test_a_cooled_source_ranks_from_its_cooldowns_expiry(chat_ready, rule):
    """The game settled an hour ago, but could not qualify until its cooldown ended."""
    policy = replace(POLICY, source_rules={
        "messages": CHAT, "activity_event": replace(GAME, source_cooldown_seconds=7200),
    })
    expiry = NOW - timedelta(seconds=10)
    game = settled_at("activity_event", NOW - timedelta(hours=1), GAME)
    chat = settled_at("messages", expiry + chat_ready, CHAT)
    history = WakeHistory(triggers={
        (None, "activity_event"): RuleTriggers(
            expiry - timedelta(seconds=7200), {date(2026, 11, 20): 1},
        ),
    })
    assert winner((game, chat), policy, history) == ("settled", rule)
    # With no closed wake to cool from, the game's own hour decides.
    assert winner((game, chat), policy, WakeHistory()) == ("settled", "activity_event")


@pytest.mark.parametrize(("chat_ready", "rule"), [
    (-TICK, "messages"), (timedelta(0), "activity_event"), (TICK, "activity_event"),
])
def test_a_capped_source_ranks_from_the_units_midnight(chat_ready, rule):
    """Hong Kong midnight is 16:00 UTC; the cap spent the day before held the game until then."""
    policy = replace(POLICY, zone=ZoneInfo("Asia/Hong_Kong"), source_rules={
        "messages": CHAT, "activity_event": replace(GAME, daily_wake_cap=1),
    })
    midnight = datetime(2026, 11, 20, 16, tzinfo=UTC)
    now = midnight + timedelta(minutes=30)
    game = settled_at("activity_event", midnight - timedelta(hours=2), GAME)
    chat = settled_at("messages", midnight + chat_ready, CHAT)
    closed = midnight - timedelta(hours=5)

    def history(count, day=date(2026, 11, 20)):
        return WakeHistory(triggers={
            (None, "activity_event"): RuleTriggers(closed, {day: count}),
        })

    assert winner((game, chat), policy, history(1), now) == ("settled", rule)
    # A cap not reached held nothing, so the game's own settling decides.
    two = replace(policy, source_rules={
        "messages": CHAT, "activity_event": replace(GAME, daily_wake_cap=2),
    })
    assert winner((game, chat), two, history(1), now) == ("settled", "activity_event")


def test_a_group_ready_through_a_clock_names_the_clock():
    """Its ordinary arrival settled too, and a chat settled long before either."""
    due = arrival("clock", NOW - timedelta(seconds=1), kind="deadline")
    old = arrival("clock", NOW - timedelta(seconds=3000))
    chat = settled_at("messages", NOW - timedelta(seconds=2000), CHAT)
    policy = replace(POLICY, batch_min=1)
    assert winner((old, due), policy, WakeHistory()) == ("clock", "default")
    assert winner((old, due, chat), policy, WakeHistory()) == ("clock", "default")
    assert winner((old, chat), policy, WakeHistory())[0] == "settled"
    cue = arrival("messages", NOW - timedelta(seconds=6), kind="strong_cue")
    assert winner((due, cue), policy, WakeHistory()) == ("strong_cue", "messages")


def test_the_forecast_names_what_the_live_decision_will():
    """It resumes at the midnight that frees the game, behind a chat that settles first."""
    policy = replace(POLICY, source_rules={
        "messages": CHAT, "activity_event": replace(GAME, daily_wake_cap=1),
    })
    history = WakeHistory(triggers={
        (None, "activity_event"): RuleTriggers(NOW, {NOW.date(): 1}),
    })
    game = arrival("activity_event", NOW - timedelta(hours=1))
    chat = arrival("messages", NOW + timedelta(minutes=5))
    ready = chat.eligible_at + timedelta(seconds=60) + TICK
    assert next_wake(((game, 0), (chat, 0)), history, NOW, policy, target=None) == (
        ready, "settled")
    assert winner((game, chat), policy, history, ready) == ("settled", "messages")


_SOURCES = ("messages", "activity_event", "social_item", "presence_event", "other")


def _scenario(rng):
    """Arrivals either side of now, under random rules, brakes, spending and failures."""
    pending = tuple(sorted((
        (GraphStimulus(
            "unit", rng.choice(
                ["new_item"] * 5 + ["strong_cue", "deadline", "review_time", "aggregate_crossing"],
            ),
            f"item-{n}", NOW + timedelta(seconds=rng.randint(-400, 300)), rng.choice(_SOURCES),
        ), rng.choice([0] * 8 + [1, 2])) for n in range(rng.randint(1, 14))
    ), key=lambda waiting: waiting[0].eligible_at))
    rules = {
        source: SourceWakeRule(
            rng.choice(["ordinary", "urgent_capable", "urgent_capable", "ride_along"]),
            quiet_seconds=rng.choice([None, 0, 20, 90.5]), batch_min=rng.choice([None, 1, 2, 4]),
            max_age_seconds=rng.choice([None, 100, 250]),
            sweep_seconds=rng.choice([None, 200, 700]),
            source_cooldown_seconds=rng.choice([0, 0, 100, 350]),
            daily_wake_cap=rng.choice([None, None, 1, 2]),
        ) for source in _SOURCES if rng.random() < .7
    }
    policy = WakePolicy(
        quiet_seconds=rng.choice([0, 30, 60]), cue_quiet_seconds=rng.choice([0, 5, 40]),
        batch_max=rng.choice([1, 2, 3, 6]), max_age_seconds=rng.choice([60, 200]),
        cooldown_seconds=rng.choice([0, 10, 120]), max_concurrent_sessions=2,
        backoff_max_seconds=rng.choice([15, 300]), batch_min=rng.choice([1, 2, 5]),
        sweep_seconds=rng.choice([300, 900]), source_rules=rules,
        zone=ZoneInfo(rng.choice(["Asia/Hong_Kong", "Asia/Kathmandu"])),
    )
    today = NOW.astimezone(policy.zone).date()
    history = WakeHistory(
        latest_settled=rng.choice([None, NOW - timedelta(seconds=rng.randint(0, 60))]),
        triggers={
            (None, key): RuleTriggers(
                NOW - timedelta(seconds=rng.randint(0, 400)), {today: rng.randint(1, 3)},
            ) for key in (*rules, "default") if rng.random() < .5
        },
    )
    target = rng.choice([None, None, rng.choice(pending)[0].graph_id])
    # Some inputs an outage gave back: each rests by itself, so it can join after younger ones.
    history = replace(history, deferred={
        (s.kind, s.graph_id, s.occurrence): (NOW - timedelta(seconds=rng.randint(0, 200)),
                                             rng.randint(1, 4))
        for s, _ in pending if rng.random() < .3
    })
    return pending, history, policy, target


def _instants(pending, history, policy):
    """Every instant at which any input to a decision can change."""
    rules = policy.source_rules.values()
    waits = {0, policy.quiet_seconds, policy.cue_quiet_seconds, policy.max_age_seconds,
             policy.sweep_seconds}
    waits |= {wait for rule in rules for wait in (
        rule.quiet_seconds, rule.max_age_seconds, rule.sweep_seconds,
    ) if wait is not None}
    exact = {s.eligible_at + timedelta(seconds=wait) for s, _ in pending for wait in waits}
    exact |= {history.ready(s, policy) for s, _ in pending}
    if history.latest_settled is not None:
        exact |= {history.latest_settled + timedelta(seconds=wait) for wait in (
            policy.cooldown_seconds,
            *(min(policy.backoff_max_seconds, policy.cooldown_seconds * n) for n in (1, 2)),
        )}
    exact |= {
        spent.last_closed + timedelta(seconds=policy.source_rules[rule].source_cooldown_seconds)
        for (_, rule), spent in history.triggers.items() if rule in policy.source_rules
    }
    today = NOW.astimezone(policy.zone).date()
    exact |= {
        datetime.combine(today + timedelta(days=n), time(), policy.zone).astimezone(UTC)
        for n in (1, 2)
    }
    return sorted({NOW} | {
        at for instant in exact for at in (instant - TICK, instant, instant + TICK) if at >= NOW
    })


def _first_admission(pending, history, policy, target):
    """The specification: decide the whole waiting set at every instant, in order."""
    def decide(at):
        batch = [(s, n) for s, n in pending if history.ready(s, policy) <= at]
        eligible = [s for s, _ in batch]
        return decide_wake(
            eligible, history, at, policy, attempts=policy.attempts(batch),
        ), eligible

    for at in _instants(pending, history, policy):
        decision, eligible = decide(at)
        if decision.reason is None or (target is not None and target not in {
            s.graph_id for s in claim_batch(eligible, policy, decision.trigger_rule)
        }):
            continue
        prior, _ = decide(at - TICK)
        if at == NOW:
            return at, decision.reason
        if prior.brake in ("cooldown", "backoff"):
            return at, prior.brake
        return at, dict(prior.source_brakes).get(decision.trigger_rule, decision.reason)
    return None


def test_a_forecast_is_the_first_instant_the_live_decision_admits():
    seen = set()
    for seed in range(600):
        pending, history, policy, target = _scenario(random.Random(seed))
        expected = _first_admission(pending, history, policy, target)
        assert next_wake(pending, history, NOW, policy, target=target) == expected, seed
        seen.add(expected and expected[1])
    # The scenarios reach every answer a forecast can give.
    assert seen == {None, "settled", "strong_cue", "batch", "max_age", "clock", "cooldown",
                    "backoff", "source_cooldown", "daily_wake_cap"}


def test_an_older_cue_whose_rest_ends_wakes_at_once_beside_a_younger_one():
    policy = replace(POLICY, cue_quiet_seconds=60)
    old, young = (GraphStimulus("unit", "strong_cue", name, NOW + timedelta(seconds=at), "messages")
                  for name, at in (("old", -600), ("young", 0)))
    given_back = NOW + timedelta(seconds=5)  # with no cooldown, the pause itself is nothing
    history = WakeHistory(deferred={("strong_cue", "old", ""): (given_back, 1)})
    assert next_wake(((old, 0), (young, 0)), history, NOW, policy, target=None) == (
        given_back, "strong_cue")


@pytest.mark.parametrize("uncapped", [False, True])
def test_a_spent_cap_costs_the_forecast_one_decision_not_one_per_arrival(monkeypatch, uncapped):
    """Arrivals run past the midnight that frees the source, which no earlier one can move."""
    policy = replace(POLICY, batch_max=80, zone=ZoneInfo("Asia/Hong_Kong"), source_rules={
        "activity_event": SourceWakeRule("ordinary", daily_wake_cap=1),
        "messages": SourceWakeRule(batch_min=1, quiet_seconds=86_400),
    })
    history = WakeHistory(triggers={
        (None, "activity_event"): RuleTriggers(NOW, {date(2026, 11, 20): 1}),
    })
    pending = [(arrival("activity_event", NOW + timedelta(seconds=30 * n)), 0) for n in range(600)]
    if uncapped:
        pending.append((arrival("messages", NOW), 0))
    decisions = []
    monkeypatch.setattr(wake, "decide_wake", lambda eligible, *args, **kwargs: (
        decisions.append(len(eligible)) or decide_wake(eligible, *args, **kwargs)
    ))
    midnight = datetime(2026, 11, 20, 16, tzinfo=UTC)
    chat_aged = NOW + timedelta(hours=1) + TICK  # the unit's own maximum age
    assert next_wake(pending, history, NOW, policy, target=None) == (
        (chat_aged, "max_age") if uncapped else (midnight, "daily_wake_cap"))
    assert len(decisions) == 2  # the instant itself, and the one just before it
