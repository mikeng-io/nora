"""A stimulus an earlier emission policy raised, under a policy that now withholds it."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command

from nora.config import AnalyticsConfig
from nora.domain.graph_stimuli import EmissionPolicy, GraphStimulus
from nora.domain.social_stream import SocialItem
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_RECEIPT,
    GRAPH_REPLAY_RECEIPT_INPUT,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.migrations_runner import alembic_config, sync_url_for
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import SOCIAL_POLL
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.memory.domain.wake import SourceWakeRule, WakeClosed, WakeFailed, WakeGroup
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject.window_mark import mark_unit_window
from tests.infra.test_item_registration import _AT, _PERSON, _ROOM, _UNIT, _registration, _Writer
from tests.infra.test_item_registration import engine as engine
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_wake_claims import POLICY, claim_store
from tests.infra.test_window_mark import _scope

STORY, POST = "story_frame", "post"
GROUP = WakeGroup(_UNIT, None)
NOW, UNTIL = _AT + timedelta(minutes=2), _AT + timedelta(minutes=10)
#: Every source on its own rule, so a withheld story would be the one to start the wake.
ORDINARY = replace(POLICY, batch_max=8, source_rules={
    "messages": SourceWakeRule(quiet_seconds=3600, max_age_seconds=7200),
    "social_item": SourceWakeRule("ordinary"),
})


def withheld(disposition):
    return replace(ORDINARY, emission=EmissionPolicy({
        "social_item:instagram": {STORY: disposition},
        # Loading refuses this one; the policy itself must refuse it too.
        "messages": {"new_item": disposition},
    }))


@pytest.fixture
def world(engine):
    """The registration fixtures' one shared room, as the wake store places it."""
    room = Conversation(
        "signal", frozenset({_ROOM}), frozenset({_PERSON}), primary_id=_ROOM, unit=_UNIT,
    )
    return SimpleNamespace(
        engine=engine, persons=Persons({}, {}),
        policy=Policy((room,), _by_id={("signal", _ROOM): room}),
    )


async def post(engine, name, kind, *, at=_AT):
    """Record one item under ordinary emission, as the poller did before the rule changed."""
    assert await SocialItemWrites(engine, registration=_registration()).insert_item(
        SocialItem("instagram", name, "generated-account", kind, at,
                   expires_at=at + timedelta(days=1) if kind == STORY else None,
                   caption="Generated caption", alt_text=None, media=()),
        person=_PERSON, origin="poll", seen_at=at,
    )
    [stimulus] = [s for s in await SqlGraphStimuli(engine).read(_UNIT)
                  if s.source == "social_item" and s.eligible_at == at]
    return stimulus.graph_id


async def say(engine):
    writer = _Writer(engine, _registration())
    await SqlRecordStore(engine, registration=writer.registration).append(
        message=writer._message(), person_id=_PERSON,
    )
    [stimulus] = [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.source == "messages"]
    return stimulus.graph_id


async def rebuild(engine, policy):
    """Rebuild the ready inputs and mark the window, keeping every stimulus already there."""
    before = await SqlGraphStimuli(engine).read(_UNIT)
    assert await bootstrap_ready(engine, policy.emission) == {_UNIT: {}}
    rooms, people = _scope()
    await mark_unit_window(
        engine, unit=_UNIT, since=_AT - timedelta(minutes=1), until=UNTIL,
        registration=_registration(emission=policy.emission),
        self_ids=lambda _platform: frozenset(), analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert await SqlGraphStimuli(engine).read(_UNIT) == before
    async with engine.connect() as conn:
        return set(await conn.scalars(sa.select(GRAPH_REPLAY_READY_INPUT.c.graph_id)))


async def outcome(world, policy, *, now=NOW):
    """What the forecast, the live groups and the claim each make of the waiting stimuli."""
    store = claim_store(world)
    step = await store.next_window_step(_UNIT, now, UNTIL, policy)
    groups = await store.groups(now, policy)
    claim = await store.claim(GROUP, now, policy)
    return step, groups, None if claim is None else {s.graph_id for s in claim.stimuli}


@pytest.mark.parametrize("disposition", ["record_only", "ignore"])
async def test_a_story_emitted_before_its_rule_is_no_input_and_starts_no_wake(world, disposition):
    story = await post(world.engine, "story", STORY)
    policy = withheld(disposition)
    assert await rebuild(world.engine, policy) == set()
    step, groups, claimed = await outcome(world, policy)
    assert (step.status, step.at, step.unclaimed_context) == ("done", None, 0)
    assert (groups, claimed) == (((), 0), None)
    # The rule alone holds it back: without one the same stored stimulus replays and wakes.
    assert await rebuild(world.engine, ORDINARY) == {story}
    step, groups, claimed = await outcome(world, ORDINARY)
    assert (step.status, step.rule) == ("advance", "settled")
    assert (groups, claimed) == (((GROUP,), 0), {story})


@pytest.mark.parametrize("disposition", ["record_only", "ignore"])
async def test_a_withheld_story_never_joins_the_wake_its_neighbours_start(world, disposition):
    await post(world.engine, "story", STORY)
    kept = await post(world.engine, "post", POST, at=_AT + timedelta(seconds=1))
    said = await say(world.engine)
    policy = withheld(disposition)
    assert await rebuild(world.engine, policy) == {kept, said}
    step, groups, claimed = await outcome(world, policy)
    assert (step.status, groups, claimed) == ("advance", ((GROUP,), 0), {kept, said})


@pytest.mark.parametrize("disposition", ["record_only", "ignore"])
async def test_a_persons_message_still_wakes_when_a_rule_names_it(world, disposition):
    said = await say(world.engine)
    policy = replace(withheld(disposition), source_rules={})
    assert await rebuild(world.engine, policy) == {said}
    step, groups, claimed = await outcome(world, policy)
    assert (step.status, groups, claimed) == ("advance", ((GROUP,), 0), {said})


@pytest.mark.parametrize("disposition", ["record_only", "ignore"])
async def test_a_settled_story_and_its_receipt_outlive_the_rule(world, disposition):
    settled = await post(world.engine, "settled", STORY)
    store = claim_store(world)
    claim = await store.claim(GROUP, NOW, ORDINARY)
    await store.settle(claim, WakeClosed(), NOW)
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_REPLAY_RECEIPT).values(
            unit=_UNIT, pass_id=claim.pass_id, clock=NOW, inputs={settled: {}},
        ))
    history = await claim_rows(world)
    assert [(row["graph_id"], row["state"]) for row in history] == [(settled, "closed")]

    await post(world.engine, "pending", STORY, at=_AT + timedelta(seconds=1))
    policy = withheld(disposition)
    assert await rebuild(world.engine, policy) == set()
    step, _, claimed = await outcome(world, policy)
    assert (step.status, claimed) == ("done", None)
    assert await claim_rows(world) == history
    async with world.engine.connect() as conn:
        receipts = (await conn.execute(sa.select(GRAPH_REPLAY_RECEIPT_INPUT))).all()
    assert [tuple(row) for row in receipts] == [(_UNIT, settled, claim.pass_id)]


async def test_a_withheld_stimulus_neither_strands_a_window_nor_needs_a_place(world):
    """A failed wake released one story; another came from a room no policy maps."""
    story = await post(world.engine, "story", STORY)
    store = claim_store(world)
    claim = await store.claim(GROUP, NOW, ORDINARY)
    await store.settle(claim, WakeFailed("error"), NOW)
    async with world.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "strong_cue", story, _AT, "social_item", room="unmapped-room",
            platform="instagram", event_kind=STORY,
        ))
    step, groups, claimed = await outcome(world, withheld("record_only"))
    assert (step.status, groups, claimed) == ("done", ((), 0), None)
    step, groups, _ = await outcome(world, ORDINARY)
    assert (step.status, groups[1]) == ("unplaced", 1)


async def test_a_feed_check_stored_without_an_event_kind_is_no_input_and_starts_no_wake(world):
    """Migration 0170 names only the platform of the checks an earlier version raised."""
    await SocialItemWrites(world.engine, registration=_registration()).record_poll(
        network="instagram", person=_PERSON, stage="probe", outcome="unchanged",
    )
    async with world.engine.begin() as conn:
        check = await conn.scalar(sa.select(SOCIAL_POLL.c.graph_id))
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "new_item", check, _AT, "social_poll", platform="instagram",
        ))
    step, groups, claimed = await outcome(world, ORDINARY)
    assert (step.status, step.unclaimed_context, groups, claimed) == ("done", 0, ((), 0), None)
    assert await rebuild(world.engine, ORDINARY) == set()

    # A message and a failed act name no event kind either, and both still wake.
    said = await say(world.engine)
    async with world.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "failed_act", said, _AT, "nora_act_outcome", room=_ROOM,
        ))
    policy = replace(ORDINARY, source_rules={})
    groups = await claim_store(world).groups(NOW, policy)
    claim = await claim_store(world).claim(GROUP, NOW, policy)
    assert groups == ((GROUP,), 0)
    assert {(s.kind, s.graph_id) for s in claim.stimuli} == {
        ("new_item", said), ("failed_act", said),
    }


@pytest.mark.before_the_drop
async def test_pre_0170_story_backfilled_on_upgrade_is_suppressed_and_preserves_receipts(world):
    """A database upgraded from 0169 backfills stimulus metadata before any suppression check."""
    settled = await post(world.engine, "settled", STORY)
    store = claim_store(world)
    claim = await store.claim(GROUP, NOW, ORDINARY)
    await store.settle(claim, WakeClosed(), NOW)
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_REPLAY_RECEIPT).values(
            unit=_UNIT, pass_id=claim.pass_id, clock=NOW, inputs={settled: {}},
        ))
    pending = await post(world.engine, "pre-0170-story", STORY, at=_AT + timedelta(seconds=1))
    marked = ("messages", "message_edit")
    async with world.engine.begin() as conn:  # Today's code uses a column of a later migration.
        for table in marked:
            await conn.execute(sa.text(
                f"ALTER TABLE {table} ADD COLUMN typed_words boolean NOT NULL DEFAULT false"))
    said = await say(world.engine)
    async with world.engine.begin() as conn:
        for table in marked:
            await conn.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN typed_words"))
    later = UNTIL + timedelta(hours=1)
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE graph_stimulus SET eligible_at = :later "
            "WHERE unit = :unit AND graph_id = :gid"
        ), {"later": later, "unit": _UNIT, "gid": said})
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "leftovers", said, later, "engagement",
            room=_ROOM, occurrence="pass:1",
        ))
    await world.engine.dispose()

    cfg = alembic_config(sync_url_for(world.engine.url.render_as_string(hide_password=False)))
    try:
        # Downgrade to 0169 drops `platform` and `event_kind`, leaving genuine pre-0170 rows.
        await asyncio.to_thread(command.downgrade, cfg, "0169_source_coverage")
        await asyncio.to_thread(command.upgrade, cfg, "0170_wake_trigger_rules")
    finally:
        # Today's code reads today's schema; the later migrations leave these fields alone.
        await asyncio.to_thread(command.upgrade, cfg, "head")

    by_key = {(s.kind, s.graph_id): s for s in await SqlGraphStimuli(world.engine).read(_UNIT)}
    assert (by_key["new_item", pending].platform, by_key["new_item", pending].event_kind) == (
        "instagram", STORY,
    )
    assert (by_key["new_item", said].platform, by_key["new_item", said].event_kind) == (
        "signal", None,
    )
    assert (by_key["leftovers", said].platform, by_key["leftovers", said].event_kind) == (
        None, None,
    )

    policy = withheld("record_only")
    assert pending not in await rebuild(world.engine, policy)
    step, groups, claimed = await outcome(world, policy)
    assert (step.status, step.at, step.unclaimed_context) == ("done", None, 0)
    assert (groups, claimed) == (((), 0), None)

    # Settled receipts and closed claim history outlive the 0169 -> 0170 upgrade intact.
    assert [(row["graph_id"], row["state"]) for row in await claim_rows(world)] == [
        (settled, "closed"),
    ]
    async with world.engine.connect() as conn:
        receipts = (await conn.execute(sa.select(GRAPH_REPLAY_RECEIPT_INPUT))).all()
    assert [tuple(row) for row in receipts] == [(_UNIT, settled, claim.pass_id)]

    # Positive control: restoring ordinary emission claims the same upgraded story.
    assert pending in await rebuild(world.engine, ORDINARY)
    step, groups, claimed = await outcome(world, ORDINARY)
    assert (step.status, step.rule) == ("advance", "settled")
    assert (groups, claimed) == (((GROUP,), 0), {pending})
