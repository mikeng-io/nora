"""The reflection preflight forecasts each direct room on its own spending, as the poller wakes."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from evals.plan import check_reflection_windows
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.wake_poller import wake_policy
from nora.config import CognitionConfig
from nora.config_wake import SourceWakeRuleConfig, WakeConfig
from nora.memory import wire
from nora.memory.domain.wake import WakeClosed, WakeGroup
from nora.subject.window_run import first_chat_wake
from tests.infra.test_retrieval_scope import AT, DM, OTHER, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_source_wake_triggers import arrive
from tests.infra.test_wake_claims import claim_store

DIRECT, SHARED = WakeGroup(UNIT, f"signal:{DM}"), WakeGroup(UNIT, None)
CONFIG = CognitionConfig(
    quiet_seconds=60, batch_min=1, cooldown_seconds=0, tick_seconds=30, timezone="Asia/Hong_Kong",
    wake=WakeConfig(sources={
        "messages": SourceWakeRuleConfig(disposition="urgent_capable", daily_wake_cap=1),
    }),
)
#: 20:00 in Hong Kong, so the next local midnight is four hours on.
MIDNIGHT = datetime(2026, 11, 1, 16, tzinfo=UTC)
#: A message is settled once strictly more than its quiet minute has passed: the third poll.
SETTLED = timedelta(seconds=90)


def rooms(scenario):
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    return wire.RetrievalAccess(
        access, LineagePolicy.from_policy(scenario.policy, access=access),
    )


def url(scenario):
    return scenario.engine.url.render_as_string(hide_password=False)


async def spend(scenario, group):
    """One wake of the group closed earlier on the same local day."""
    earlier = AT - timedelta(hours=2)
    room = DM if group == DIRECT else ROOM
    arrived = earlier - timedelta(minutes=2)
    await arrive(scenario, f"spent-{room}", "messages", at=arrived, room=room)
    store = claim_store(scenario)
    claim = await store.claim(group, earlier, wake_policy(CONFIG))
    assert claim is not None
    await store.settle(claim, WakeClosed(), earlier)


async def first(scenario, anchor):
    return await first_chat_wake(
        url(scenario), platform="signal", room=anchor, since=AT, until=AT + timedelta(hours=1),
        config=CONFIG, self_ids=lambda _platform: frozenset(), access=rooms(scenario),
    )


@pytest.mark.parametrize(("spent", "arriving", "expected"), [
    (DIRECT, (DM,), MIDNIGHT),
    (None, (DM,), AT + timedelta(seconds=1) + SETTLED),
    # Either side's spent cap leaves the other free.
    (SHARED, (DM,), AT + timedelta(seconds=1) + SETTLED),
    (DIRECT, (DM, ROOM), AT + timedelta(minutes=10) + SETTLED),
    (SHARED, (ROOM,), MIDNIGHT),
])
async def test_each_room_scope_is_forecast_against_its_own_spent_cap(
    scenario, spent, arriving, expected,
):
    if spent is not None:
        await spend(scenario, spent)
    for n, room in enumerate(arriving):
        await scenario.item(
            f"new-{room}", room=room, dm=room == DM, person=OTHER,
            at=AT + timedelta(seconds=1, minutes=10 * n),
        )
    at = await first(scenario, arriving[0])
    # The poll is the first on its 30-second grid that the admission allows.
    assert at is not None and expected - timedelta(seconds=30) < at <= expected


async def test_the_plan_refuses_a_window_that_ends_before_the_direct_rooms_midnight(scenario):
    await spend(scenario, DIRECT)
    await scenario.item("new", room=DM, dm=True, person=OTHER, at=AT + timedelta(seconds=1))
    at_ms = int(AT.timestamp() * 1000)

    def case(hours):
        window = SimpleNamespace(
            since_ms=None, until_ms=at_ms + hours * 3_600_000, duration=None,
        )
        return SimpleNamespace(
            id="generated", world=SimpleNamespace(handles={}),
            anchor=SimpleNamespace(before_ms=at_ms, platform="signal", conversation_id=DM),
            stimuli=(SimpleNamespace(id="window", window=window),),
        )

    access = rooms(scenario)
    with pytest.raises(ValueError, match="ends before first wake at 2026-11-02T00:00:00"):
        await check_reflection_windows(case(1), url(scenario), CONFIG, access)
    await check_reflection_windows(case(4), url(scenario), CONFIG, access)
