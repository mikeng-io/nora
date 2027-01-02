"""One emission policy for a source's live intake, its replayed window and its replay inputs."""


from datetime import UTC, timedelta

import pytest
import sqlalchemy as sa

from nora.config import AnalyticsConfig
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.social_stream import SocialItem
from nora.infra.sql.cognitive_graph_schema import EDGE, PRESENCE_EVENT, REGISTRY
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import SOCIAL_PERCEPTION
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.memory.domain.wake import SourceWakeRule, WakeHistory, WakePolicy, decide_wake
from nora.subject.window_mark import mark_unit_window
from nora.subject.window_presence import mark_presence_events
from tests.infra.rollup_fixtures import RollupFixture
from tests.infra.test_item_registration import _AT, _PERSON, _UNIT, _registration
from tests.infra.test_item_registration import engine as engine
from tests.infra.test_presence_events import _HERE, _MIN, _T0, _THERE, _changes, _polls, _stay
from tests.infra.test_window_mark import _clear_stimuli, _scope, _stamp_health_recorded

STORY, POST = "story_frame", "post"
ORDINARY = SourceWakeRule("ordinary", batch_min=1)


async def _post(writes, kind):
    """The live poller's two writes: the item, then its first successful media reading."""
    assert await writes.insert_item(
        SocialItem("instagram", f"generated-{kind}", "generated-account", kind, _AT,
                   expires_at=_AT + timedelta(days=1) if kind == STORY else None,
                   caption="Generated caption", alt_text=None, media=()),
        person=_PERSON, origin="poll", seen_at=_AT,
    )
    await writes.record_perception(
        network="instagram", item_id=f"generated-{kind}", person=_PERSON, units=(_UNIT,),
        origin="poll", outcome="ok", calls=1, at=_AT + timedelta(seconds=5),
    )


async def _raised(engine):
    return [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.source == "social_item"]


def _identity(stimuli):
    return sorted((s.graph_id, s.kind, s.occurrence, s.platform, s.event_kind) for s in stimuli)


@pytest.mark.parametrize("suppressed", ["record_only", "ignore", "ride_along", "rule_rides"])
async def test_story_frames_stay_quiet_while_posts_wake_live_and_in_a_window(engine, suppressed):
    """The frame and the post differ only in kind, so only the kind can tell them apart."""
    by_rule = suppressed == "rule_rides"
    emission = EmissionPolicy({} if by_rule else {
        "social_item:instagram": {STORY: suppressed, POST: "ordinary"},
    })
    policy = WakePolicy(
        quiet_seconds=1, cue_quiet_seconds=1, batch_max=8, max_age_seconds=60, cooldown_seconds=0,
        max_concurrent_sessions=1, backoff_max_seconds=0, batch_min=9, emission=emission,
        source_rules={
            f"social_item:instagram:{STORY}": (
                SourceWakeRule("ride_along") if by_rule else ORDINARY
            ),
            f"social_item:instagram:{POST}": ORDINARY,
        }, zone=UTC,
    )
    registration = _registration(emission=emission)
    writes = SocialItemWrites(engine, registration=registration)
    for kind in (STORY, POST):
        await _post(writes, kind)
    # The reading landed on the wall clock; put it inside the generated window.
    async with engine.begin() as conn:
        await conn.execute(sa.update(SOCIAL_PERCEPTION).values(
            recorded_at=_AT + timedelta(seconds=5),
        ))
    live = await _raised(engine)

    await _clear_stimuli(engine)
    rooms, people = _scope()
    marks = [await mark_unit_window(
        engine, unit=_UNIT, since=_AT - timedelta(minutes=1), until=_AT + timedelta(minutes=5),
        registration=registration, self_ids=lambda _platform: frozenset(),
        analytics_cfg=AnalyticsConfig(), unit_rooms=rooms, people=people,
    ) for _ in range(2)]
    marked = await _raised(engine)

    kinds = [POST] if suppressed in ("record_only", "ignore") else [POST, STORY]
    assert _identity(marked) == _identity(live)
    for stimuli in (live, marked):
        # The item and its media reading each carry the kind their rule is chosen by.
        assert sorted((s.event_kind, s.occurrence) for s in stimuli) == [
            (kind, occurrence) for kind in kinds for occurrence in ("", "media_reading")
        ]
        now = max(s.eligible_at for s in stimuli) + timedelta(hours=1)
        stories = [s for s in stimuli if s.event_kind == STORY]
        assert decide_wake(stories, WakeHistory(), now, policy, attempts=0).brake == "empty"
        woke = decide_wake(stimuli, WakeHistory(), now, policy, attempts=0)
        assert (woke.reason, woke.trigger_rule) == ("settled", f"social_item:instagram:{POST}")
    assert [mark.counts["social_item"] for mark in marks] == [len(marked)] * 2


async def _ready_events(record):
    ready, event = GRAPH_REPLAY_READY_INPUT.c, PRESENCE_EVENT.c
    async with record.engine.connect() as conn:
        return sorted(await conn.scalars(sa.select(event.event).join(
            GRAPH_REPLAY_READY_INPUT,
            (ready.graph_id == event.graph_id) & (ready.unit == event.unit),
        )))


async def test_a_healthy_event_the_policy_only_records_is_never_marked_or_replayed(engine):
    emission = EmissionPolicy({"presence_event": {"trip_began": "record_only"}})
    record = RollupFixture(engine, emission=emission)
    person = record.people[0]
    await _polls(record)
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:  # the collector located them on the generated clock too
        await conn.execute(sa.text(
            "UPDATE presence_member_state SET recorded_at = to_timestamp(at_ms / 1000.0)",
        ))
    await _stay(record, person, 0, 30)
    for step, minute in enumerate((35, 38, 41), 1):  # under way between the two stays
        await record.fix(person, _T0 + minute * _MIN, lat=_HERE[0] - step * .025,
                         lng=_HERE[1] + step * .025, driving=True)
    await _stay(record, person, 46, 90, _THERE)
    await _stay(record, person, 92, 94)
    through = _T0 + 150 * _MIN
    await record.runner.rebuild(through_ms=through)
    # The rebuild queued its own replay inputs, through the same policy.
    stimulating = ["stay_began", "stay_began", "stay_ended", "stay_ended", "trip_ended"]
    assert await _ready_events(record) == stimulating
    # Forget the events so the window records them first, as it does for one live never saw.
    async with engine.begin() as conn:
        e = PRESENCE_EVENT.c
        await conn.execute(sa.delete(GRAPH_REPLAY_READY_INPUT))
        await conn.execute(sa.delete(EDGE))
        ids = (await conn.scalars(sa.delete(PRESENCE_EVENT).returning(e.graph_id))).all()
        await conn.execute(sa.delete(REGISTRY).where(REGISTRY.c.id.in_(ids)))

    async def mark():
        async with engine.begin() as conn:
            marked = await mark_presence_events(
                conn, record.registration, unit=record.unit, members=record.people,
                since_ms=_T0 - _MIN, until_ms=through, gap_ms=15 * _MIN,
                radius_m=120, min_dwell_ms=10 * _MIN,
            )
        return marked.count, sorted(s.event_kind for s in await _changes(record))

    first = await mark()
    async with engine.connect() as conn:
        healthy = sorted(await conn.scalars(sa.select(e.event).where(e.source_healthy)))
    # The trip's start was proved and recorded; only its stimulus is withheld.
    assert healthy == sorted([*stimulating, "trip_began"])
    assert first == (len(stimulating), stimulating)
    assert await mark() == first

    # A template is judged by its own rules: the default policy would replay the trip's start.
    await _clear_stimuli(engine)
    assert await bootstrap_ready(engine, emission) == {record.unit: {}}
    assert await _ready_events(record) == stimulating
    assert await bootstrap_ready(engine) == {record.unit: {}}
    assert await _ready_events(record) == sorted([*stimulating, "trip_began"])


async def test_a_social_item_is_a_replay_input_only_under_a_rule_that_raises_it(engine):
    emission = EmissionPolicy({"social_item:instagram": {STORY: "record_only"}})
    writes = SocialItemWrites(engine, registration=_registration(emission=emission))
    for kind in (STORY, POST):
        await _post(writes, kind)
    await _clear_stimuli(engine)

    async def inputs(*policy):
        assert await bootstrap_ready(engine, *policy) == {_UNIT: {}}
        ready = GRAPH_REPLAY_READY_INPUT.c
        async with engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.count()).where(
                ready.source == "social_item",
            ))

    assert (await inputs(emission), await inputs()) == (1, 2)
