"""Source rules over durable claims: who is claimed first, and what each closed wake spends."""

from dataclasses import replace
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import EmissionPolicy, GraphStimulus
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import wire
from nora.memory.domain.wake import SourceWakeRule, WakeClosed, WakeFailed, WakeGroup
from nora.obs.metrics import Metrics
from tests.infra.test_retrieval_scope import AT, DM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP, ORIGIN, POLICY, claim_store

DIRECT = WakeGroup(UNIT, f"signal:{DM}")
GAME = "activity_event"
RULES = {
    "messages": SourceWakeRule(),
    GAME: SourceWakeRule("ordinary", source_cooldown_seconds=3600, daily_wake_cap=2),
}
HOURLY = replace(POLICY, source_rules=RULES, zone=ZoneInfo("Asia/Hong_Kong"))


async def arrive(scenario, graph_id, source, *, at=AT, room=ORIGIN, **fields):
    await scenario.item(graph_id, unit=UNIT)
    async with scenario.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            UNIT, "new_item", graph_id, at - timedelta(seconds=5), source, room=room, **fields,
        ))


async def wake(store, at, *, policy=HOURLY, outcome=None, group=GROUP):
    claim = await store.claim(group, at, policy)
    if claim is not None:
        await store.settle(claim, outcome or WakeClosed(), at)
    return claim


async def test_the_trigger_is_claimed_ahead_of_a_full_batch_of_older_ride_alongs(scenario):
    policy = replace(POLICY, batch_max=3, source_rules={
        GAME: SourceWakeRule("ride_along"), "messages": SourceWakeRule(),
    })
    for n in range(policy.batch_max):
        await arrive(scenario, f"game-{n}", GAME, at=AT - timedelta(seconds=60 - n))
    store = claim_store(scenario)
    assert await store.groups(AT, policy) == ((), 0)
    assert await wake(store, AT, policy=policy) is None
    await arrive(scenario, "chat", "messages")
    assert await store.groups(AT, policy) == ((GROUP,), 0)
    claim = await wake(store, AT, policy=policy)
    assert [s.graph_id for s in claim.stimuli] == ["game-0", "game-1", "chat"]
    assert claim.trigger_rule == "messages"
    assert await wake(store, AT, policy=policy) is None


async def test_a_source_rule_resolves_from_the_stored_platform_and_event_kind(scenario):
    policy = replace(POLICY, source_rules={
        "activity_event:spotify:session_ended": SourceWakeRule("ride_along"),
        "activity_event:steam": SourceWakeRule("ordinary"),
    })
    await arrive(scenario, "song", GAME, platform="spotify", event_kind="session_ended")
    store = claim_store(scenario)
    assert await wake(store, AT, policy=policy) is None
    await arrive(scenario, "game", GAME, platform="steam", event_kind="session_ended")
    claim = await wake(store, AT, policy=policy)
    assert claim.trigger_rule == "activity_event:steam"
    assert {s.platform for s in claim.stimuli} == {"spotify", "steam"}


@pytest.mark.parametrize("cause", ["error", "cancelled", "timeout", "bound", "room_busy"])
async def test_only_a_closed_wake_spends_its_source(scenario, cause):
    await arrive(scenario, "game", GAME)
    store = claim_store(scenario)
    assert await wake(store, AT, outcome=WakeFailed(cause)) is not None
    # The same source retries at once: the failure spent neither its cooldown nor its cap.
    assert await wake(store, AT + timedelta(seconds=1)) is not None
    await arrive(scenario, "later", GAME)
    assert await wake(store, AT + timedelta(seconds=2)) is None


async def test_an_expired_claim_spends_nothing(scenario):
    await arrive(scenario, "game", GAME)
    store = claim_store(scenario)
    assert await store.claim(GROUP, AT, HOURLY) is not None
    late = AT + timedelta(hours=2)
    await store.recover(late, timedelta(hours=1))
    assert await wake(store, late) is not None


async def test_a_restart_rebuilds_cooldown_and_cap_and_forecasts_both(scenario):
    """Each store is new, as after a restart, and the forecast names when the live claim opens."""
    until = AT + timedelta(days=2)

    async def forecast(now):
        return await claim_store(scenario).next_window_step(UNIT, now, until, HOURLY)

    await arrive(scenario, "game-0", GAME)
    assert await wake(claim_store(scenario), AT) is not None
    await arrive(scenario, "game-1", GAME)
    cooled = AT + timedelta(hours=1)
    step = await forecast(AT + timedelta(seconds=1))
    assert (step.at, step.rule) == (cooled, "source_cooldown")
    assert await wake(claim_store(scenario), cooled - timedelta(seconds=1)) is None
    assert await wake(claim_store(scenario), cooled) is not None

    await arrive(scenario, "game-2", GAME)
    local = cooled.astimezone(HOURLY.zone)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    step = await forecast(cooled + timedelta(hours=2))
    assert (step.at, step.rule) == (midnight, "daily_wake_cap")
    assert await wake(claim_store(scenario), midnight - timedelta(seconds=1)) is None
    assert await wake(claim_store(scenario), midnight) is not None


async def spending(scenario, now, *, waiting_since, policy=HOURLY):
    waiting = GraphStimulus(UNIT, "new_item", "waiting", waiting_since, GAME)
    async with scenario.engine.connect() as conn:
        return (await wire.spent_triggers(conn, UNIT, now, policy, (waiting,))).get((None, GAME))


async def test_a_replay_does_not_count_wakes_closed_after_its_clock(scenario):
    await arrive(scenario, "game", GAME)
    assert await wake(claim_store(scenario), AT) is not None
    today = AT.astimezone(HOURLY.zone).date()
    assert await spending(scenario, AT - timedelta(seconds=1), waiting_since=AT) is None
    assert (await spending(scenario, AT, waiting_since=AT)).closed == {today: 1}


async def test_a_brake_that_let_go_while_the_source_waited_is_still_read(scenario):
    """The cap spent yesterday held the game to midnight, so its turn counts from there."""
    local = AT.astimezone(HOURLY.zone)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    capped = replace(HOURLY, source_rules={
        "messages": SourceWakeRule(), GAME: SourceWakeRule("ordinary", daily_wake_cap=1),
    })
    await arrive(scenario, "game", GAME)
    assert await wake(claim_store(scenario), AT, policy=capped) is not None
    now = midnight + timedelta(minutes=10)
    # The held game arrived first by hours; the chat settled five minutes before midnight.
    await arrive(scenario, "held", GAME, at=AT + timedelta(minutes=1))
    await arrive(scenario, "chat", "messages", at=midnight - timedelta(minutes=5))
    spent = await spending(scenario, now, waiting_since=AT + timedelta(minutes=1), policy=capped)
    assert spent.closed == {local.date(): 1}
    claim = await claim_store(scenario).claim(GROUP, now, capped)
    assert claim.trigger_rule == "messages"
    assert {s.graph_id for s in claim.stimuli} == {"held", "chat"}
    # A game that arrives after the midnight reset never waited for it.
    assert await spending(scenario, now, waiting_since=now, policy=capped) is None


async def test_a_direct_room_spends_its_own_cooldown(scenario):
    store = claim_store(scenario)
    await arrive(scenario, "direct", GAME, room=DM)
    claim = await wake(store, AT, group=DIRECT)
    assert [s.graph_id for s in claim.stimuli] == ["direct"]
    soon = AT + timedelta(seconds=1)
    await arrive(scenario, "shared", GAME)
    await arrive(scenario, "direct-2", GAME, room=DM)
    assert await wake(store, soon, group=DIRECT) is None
    claim = await wake(store, soon)
    assert [s.graph_id for s in claim.stimuli] == ["shared"]


async def test_a_held_source_joins_the_wake_chat_starts_and_is_counted(scenario):
    store = claim_store(scenario)
    store._metrics = metrics = Metrics()
    await arrive(scenario, "game", GAME)
    await wake(store, AT)
    await arrive(scenario, "game-2", GAME)
    assert await wake(store, AT + timedelta(seconds=1)) is None
    await arrive(scenario, "chat", "messages")
    claim = await wake(store, AT + timedelta(seconds=2))
    assert {s.graph_id for s in claim.stimuli} == {"game-2", "chat"}
    assert claim.trigger_rule == "messages"
    assert claim.source_brakes == ((GAME, "source_cooldown"),)
    assert metrics.get("nora_cognition_wake_source_brakes_total", trigger_rule=GAME,
                       brake="source_cooldown") == 2
    # Chat started it, so the game's own count is unchanged.
    c = GRAPH_STIMULUS_CLAIM.c
    async with scenario.engine.connect() as conn:
        spent = set((await conn.execute(sa.select(c.graph_id, c.trigger_rule))).tuples())
    assert spent == {("game", GAME), ("game-2", "messages"), ("chat", "messages")}


async def test_intake_writes_no_stimulus_for_an_event_kind_it_only_records(scenario):
    from nora.infra.sql.item_registration import raise_item_stimulus

    emission = EmissionPolicy({GAME: {"session_ended": "ordinary"}})
    async with scenario.engine.begin() as conn:
        for graph_id, kind in (("ended", "session_ended"), ("began", "session_began")):
            await scenario.item(graph_id, unit=UNIT)
            await raise_item_stimulus(
                conn, GAME, unit=UNIT, graph_id=graph_id, at=AT, platform="steam",
                event_kind=kind, emission=emission,
            )
        s = GRAPH_STIMULUS.c
        rows = (await conn.execute(sa.select(s.graph_id, s.platform, s.event_kind))).all()
    assert [tuple(row) for row in rows] == [("ended", "steam", "session_ended")]
