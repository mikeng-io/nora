"""The reflection preflight forecasts each direct room on its own spending, as the poller wakes."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.plan import check_reflection_windows
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.wake_poller import wake_policy
from nora.config import CognitionConfig
from nora.config_wake import SourceWakeRuleConfig, WakeConfig
from nora.infra.sql.schema import MESSAGES
from nora.memory import wire
from nora.memory.domain.wake import WakeClosed, WakeGroup
from nora.policy import Policy
from nora.subject.bridge_stubs import DISCORD_CHANNELS_ENV
from nora.subject.case_identity import case_rooms
from nora.subject.eval_evidence import EvidenceError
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


async def first(scenario, anchor, *, until=AT + timedelta(hours=1), access=None, platform="signal"):
    return await first_chat_wake(
        url(scenario), platform=platform, room=anchor, since=AT, until=until,
        config=CONFIG, self_ids=lambda _platform: frozenset(), access=access or rooms(scenario),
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


async def test_an_unmapped_direct_room_is_refused_as_the_run_refuses_it(scenario):
    """The direct cap is spent; folded into the shared rooms its message would wake at once."""
    await spend(scenario, DIRECT)
    await scenario.item("shared-anchor", room=ROOM, at=AT + timedelta(minutes=50))
    arrived, until = AT + timedelta(seconds=1), AT + timedelta(hours=1)
    await scenario.item("new", room=DM, dm=True, person=OTHER, at=arrived)
    await arrive(scenario, "new-stimulus", "messages", at=arrived + timedelta(seconds=5), room=DM)

    async def execution():
        return await claim_store(scenario).next_window_step(UNIT, AT, until, wake_policy(CONFIG))

    # Mapped, both hold the direct message to its own midnight and wake for the shared room.
    assert await first(scenario, ROOM) == AT + timedelta(minutes=50) + SETTLED
    assert (await execution()).status != "unplaced"

    kept = tuple(room for room in scenario.policy.conversations if room.primary_id != DM)
    scenario.policy = Policy(kept, _by_id={("signal", room.primary_id): room for room in kept})
    with pytest.raises(EvidenceError, match="window wake stimulus has unplaced room"):
        await first(scenario, ROOM)
    assert (await execution()).status == "unplaced"
    # A window that ends before the message arrives never holds it, so neither side refuses.
    until = AT + timedelta(milliseconds=500)
    assert await first(scenario, ROOM, until=until) == AT + timedelta(minutes=50) + SETTLED
    assert (await execution()).status != "unplaced"


async def test_a_server_channel_is_placed_only_by_the_runs_channel_snapshot(
    scenario, tmp_path, monkeypatch,
):
    """`[[conversations]] guild` names no channel, so its rooms come from the snapshot."""
    identity, policy = tmp_path / "identity.toml", tmp_path / "policy.toml"
    identity.write_text(f'[persons.{OTHER}]\nname = "Generated"\n')
    policy.write_text(
        '[[conversations]]\nplatform = "discord"\nguild = "100000000000000001"\n'
        f'label = "Generated server"\npersons = "*"\nunit = "{UNIT}"\n',
    )
    channel = "100000000000000001/200000000000000002"
    arrived = AT + timedelta(seconds=1)
    await scenario.item("posted", room=channel, at=arrived)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(platform="discord"))

    async def poll():
        return await first(
            scenario, channel, platform="discord", access=case_rooms(identity, policy),
        )

    monkeypatch.delenv(DISCORD_CHANNELS_ENV, raising=False)
    with pytest.raises(EvidenceError, match="unplaced room"):
        await poll()
    snapshot = tmp_path / "channels.json"
    snapshot.write_text(json.dumps({"100000000000000001": {"200000000000000002": "general"}}))
    monkeypatch.setenv(DISCORD_CHANNELS_ENV, str(snapshot))
    at = await poll()
    assert at is not None and arrived + timedelta(seconds=60) < at <= arrived + SETTLED
