"""Source rules over durable claims: who is claimed first, and what each closed wake spends."""

from dataclasses import replace
from datetime import UTC, timedelta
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
    }, emission=EmissionPolicy({GAME: {"session_ended": "ordinary"}}))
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

    emission = EmissionPolicy({
        GAME: {"session_ended": "ordinary", "session_began": "record_only"},
    })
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


async def test_the_spent_read_touches_only_the_rules_whose_stimuli_wait(scenario):
    """Thousands of closed chat wakes sit in the same span as the one old game's."""
    await arrive(scenario, "game", GAME)
    assert await wake(claim_store(scenario), AT) is not None
    async with scenario.engine.begin() as conn:
        for statement in CHAT_WAKES:
            await conn.execute(sa.text(statement), {"unit": UNIT, "at": AT, "wakes": 5000})
        await conn.execute(sa.text("ANALYZE graph_stimulus_claim"))
    now = AT + timedelta(hours=6)
    # The chat is braked too, but has waited only a minute: its own span holds no old wake.
    policy = replace(HOURLY, zone=UTC, source_rules={
        "messages": SourceWakeRule(source_cooldown_seconds=60), GAME: RULES[GAME],
    })
    midnight = (AT + timedelta(days=1)).replace(hour=0)
    waiting = (
        GraphStimulus(UNIT, "new_item", "old", AT + timedelta(minutes=1), GAME),
        GraphStimulus(UNIT, "new_item", "chat", midnight + timedelta(minutes=5), "messages"),
    )
    sent = []

    def capture(_conn, _cursor, statement, parameters, *_):
        sent.append((statement, parameters))

    listener = (scenario.engine.sync_engine, "before_cursor_execute", capture)
    async with scenario.engine.connect() as conn:
        sa.event.listen(*listener)
        try:
            spent = await wire.spent_triggers(conn, UNIT, now, policy, waiting[:1])
            both = await wire.spent_triggers(
                conn, UNIT, midnight + timedelta(minutes=6), policy, waiting,
            )
        finally:
            sa.event.remove(*listener)
        assert set(spent) == set(both) == {(None, GAME)}
        assert both[None, GAME].closed == {AT.date(): 1}
        for statement, parameters in sent:
            [[plan]] = (await conn.exec_driver_sql(
                f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters,
            )).scalars()
            assert rows_read(plan["Plan"]) <= 5, plan


#: Each chat wake closed one stimulus of its own, a second apart, after the game's.
CHAT_WAKES = (
    """INSERT INTO registry (id, unit, kind)
       SELECT 'chat-' || n, :unit, 'item' FROM generate_series(1, :wakes) n""",
    """INSERT INTO graph_stimulus (unit, kind, graph_id, eligible_at, source)
       SELECT :unit, 'new_item', 'chat-' || n, CAST(:at AS timestamptz) + n * interval '1 second',
              'messages' FROM generate_series(1, :wakes) n""",
    """INSERT INTO graph_stimulus_claim
              (unit, kind, graph_id, occurrence, claimant, pass_id, state, claimed, settled,
               trigger_rule)
       SELECT :unit, 'new_item', 'chat-' || n, '', 'wake', 'wake:chat-' || n, 'closed',
              CAST(:at AS timestamptz) + n * interval '1 second',
              CAST(:at AS timestamptz) + n * interval '1 second', 'messages'
       FROM generate_series(1, :wakes) n""",
)


def rows_read(node):
    """Rows every scan below `node` fetched, kept or filtered out."""
    own = (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
           + node.get("Rows Removed by Index Recheck", 0)) if "Scan" in node["Node Type"] else 0
    return own + sum(map(rows_read, node.get("Plans", ())))
