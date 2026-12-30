"""Window marking raises every unit input's stimulus through the live writers."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.analytics.units import PersonScope
from nora.config import AnalyticsConfig
from nora.domain.activity import ActivityObservation, Milestone
from nora.domain.mobility import DWELL_CAP_MS, Stay
from nora.domain.models import EditTarget, PersonRef, Touch
from nora.domain.observations import Observation, PollPayload, SourceScope
from nora.domain.presence import PresenceFix, WireState
from nora.domain.rollup import stay_to_json
from nora.domain.social_stream import PARTLY_READ, SocialItem
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.activity_schema import EVENT as ACTIVITY_EVENT
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    DISPUTE,
    EDGE,
    GRAPH_STIMULUS,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import stimulates_graph_item
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.rollups import UnitRooms
from nora.infra.sql.schema import (
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_FOLD_STATE,
    SOCIAL_ITEM_STATE,
    SOCIAL_PERCEPTION,
)
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.memory import ITEM_SOURCES
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.domain.acts import Outcome
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject.eval_evidence import EvidenceError
from nora.subject.window_mark import (
    _KNOWN_ITEM_SOURCES,
    _NON_STIMULATING_SOURCES,
    _subject_analytics_scope,
    mark_unit_window,
)
from nora.subject.window_presence import mark_presence_events
from tests.infra.test_act_envelope import _act
from tests.infra.test_item_registration import (
    _AT,
    _AUTHOR,
    _CIRCLE,
    _MS,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)

_SELF = frozenset({"generated-nora"})


def _scope() -> tuple[UnitRooms, dict[str, PersonScope]]:
    rooms = UnitRooms(_UNIT, (("signal", _ROOM),), (_PERSON,), {("signal", _AUTHOR): _PERSON})
    people = {_PERSON: PersonScope(subject=_PERSON, circles=(_CIRCLE,))}
    return rooms, people


async def _clear_stimuli(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_STIMULUS))


async def _stamp_health_recorded(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE source_health SET recorded_at = to_timestamp(at_ms / 1000.0)",
        ))


@pytest.mark.parametrize(("outcome", "reason"), [
    ("ok", None), ("unavailable", f"{PARTLY_READ}vision")], ids=["read", "read in part"])
async def test_window_mark_strong_cue_new_item_excludes_own_and_is_idempotent(
    engine: AsyncEngine, outcome, reason,
) -> None:
    now = _AT + timedelta(minutes=1)
    reg = _registration(clock=lambda: now)
    writer = _Writer(engine, reg)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)

    # Ordinary message -> new_item; first-person statement -> strong_cue; Nora's own -> excluded.
    plain = replace(writer._message(), timestamp=int(now.timestamp() * 1000), body="Rain today.")
    await records.append(message=plain, person_id=_PERSON)
    cue_at = now + timedelta(seconds=10)
    cue = replace(plain, timestamp=int(cue_at.timestamp() * 1000), body="I will bring tea.")
    cue_id = await records.append(message=cue, person_id=_PERSON)
    own_at = now + timedelta(seconds=20)
    own = replace(plain, timestamp=int(own_at.timestamp() * 1000), sender_id="generated-nora")
    await records.append(message=own, is_nora=True)

    # Touch by Nora excluded; touch by member included.
    rx_at = now + timedelta(seconds=30)
    touch = Touch("reaction", EditTarget(sent_ts=int(cue_at.timestamp() * 1000)), emoji="👍")
    await records.append_reaction(
        message_id=cue_id,
        message=replace(cue, timestamp=int(rx_at.timestamp() * 1000), touch=touch),
        person_id=_PERSON,
    )
    await records.append_reaction(
        message_id=cue_id,
        message=replace(
            cue, sender_id="generated-nora",
            timestamp=int((rx_at + timedelta(seconds=1)).timestamp() * 1000),
            touch=touch,
        ),
        person_id=None,
    )

    # Platform observation -> new_item; social item + ok reading -> strong_cue + media_reading.
    obs_at = now + timedelta(seconds=40)
    await SqlObservationStore(engine, registration=reg).append(
        observation=Observation(
            object_kind="poll", scope=SourceScope("signal", "acc", _ROOM),
            object_ref="poll-1", operation="create",
            payload=PollPayload(question="Tea?", options=(("a", "Yes"),), state="open"),
            actor_id=_AUTHOR, actor_status="known",
            received_ms=int(obs_at.timestamp() * 1000), occurred_ms=int(obs_at.timestamp() * 1000),
            time_quality="upstream",
        ),
        event_id="ev-1", source_digest="dig-1",
    )
    social = SocialItemWrites(engine, registration=reg)
    soc_at = now + timedelta(seconds=50)
    await social.insert_item(
        SocialItem(
            "instagram", "post-1", "acct", "post", soc_at,
            expires_at=None, caption="I love matcha", alt_text=None, media=(),
        ),
        person=_PERSON, origin="poll", seen_at=soc_at,
    )
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOCIAL_PERCEPTION).values(
            network="instagram", item_id="post-1", person=_PERSON, units=[_UNIT],
            origin="poll", outcome=outcome, reason=reason, calls=1,
            at=soc_at + timedelta(seconds=5),
            recorded_at=soc_at + timedelta(seconds=5),
        ))

    # Failed act outcome keeps the failed_act exception; done act outcome raises nothing.
    acts = SqlActStore(engine, reg)
    done_act = _act(context=None)
    done_act = replace(done_act, authority=replace(
        done_act.authority, unit=_UNIT, room=f"signal:{_ROOM}",
    ))
    assert await acts.reserve(done_act)
    await acts.observe(done_act, Outcome("done"))
    fail_act = replace(done_act, identity=replace(done_act.identity, ordinal=2))
    assert await acts.reserve(fail_act)
    await acts.observe(fail_act, Outcome("failed"))

    # Wipe stimuli so we prove mark_unit_window recreates the exact live set from stored rows.
    await _clear_stimuli(engine)
    rooms, people = _scope()
    since, until = _AT, _AT + timedelta(minutes=5)
    first = await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    raised = await SqlGraphStimuli(engine).read(_UNIT)
    by_pair = {(s.source, s.kind, s.occurrence) for s in raised}
    assert ("messages", "new_item", "") in by_pair
    assert ("messages", "strong_cue", "") in by_pair
    assert ("message_reaction", "new_item", "") in by_pair
    assert ("platform_observation", "new_item", "") in by_pair
    assert ("social_item", "strong_cue", "") in by_pair
    assert ("social_item", "new_item", "media_reading") in by_pair
    assert ("nora_act_outcome", "failed_act", "") in by_pair
    # Own message, own reaction, and done act outcome produced no stimuli.
    assert sum(1 for s in raised if s.source == "messages") == 2
    assert sum(1 for s in raised if s.source == "message_reaction") == 1
    assert sum(1 for s in raised if s.source == "nora_act_outcome") == 1
    assert first.counts["messages"] == 2

    # Second mark is a no-op: identical rows, no duplicates.
    await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert await SqlGraphStimuli(engine).read(_UNIT) == raised


async def test_window_mark_re_reads_tagging_everyone_as_addressing_her(
    engine: AsyncEngine,
) -> None:
    """The cue is computed when a message is written and again from the stored row when the
    window is marked; both must give the same answer, so the stored envelope keeps the flag."""
    now = _AT + timedelta(minutes=1)
    reg = _registration(clock=lambda: now)
    records = SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF)
    plain = replace(
        _Writer(engine, reg)._message(), timestamp=int(now.timestamp() * 1000), body="Dinner?")
    await records.append(message=plain, person_id=_PERSON)
    tagged = replace(
        plain, timestamp=int((now + timedelta(seconds=10)).timestamp() * 1000),
        tags_everyone=True)
    await records.append(message=tagged, person_id=_PERSON)

    def addressed(stimuli) -> int:
        return sum(1 for s in stimuli if s.source == "messages" and "addresses_nora" in s.cues)

    written = await SqlGraphStimuli(engine).read(_UNIT)
    assert addressed(written) == 1, "written: only the tagged message addresses her"

    await _clear_stimuli(engine)
    rooms, people = _scope()
    await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=_AT + timedelta(minutes=5), registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )

    assert addressed(await SqlGraphStimuli(engine).read(_UNIT)) == 1


async def _seed_stay_build(
    engine: AsyncEngine, reg, *, started_ms: int, ended_ms: int,
    open_start_ms: int | None = None, open_dwell_ms: int = 600_000,
) -> int:
    del reg
    async with engine.begin() as conn:
        build_id = int(await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="t", params_sha256="p", status="current",
            through_ms=ended_ms + DWELL_CAP_MS,
        ).returning(ROLLUP_BUILD.c.id)))
        stay_gid = f"agg:stay:{started_ms}"
        await conn.execute(sa.insert(REGISTRY).values(
            id=stay_gid, unit=_UNIT, kind="aggregate", table_name="presence_stays",
        ))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id=_PERSON, person_id=_PERSON, circle_id=_CIRCLE,
            started_ts=started_ms, ended_ts=ended_ms, lat=22.3, lng=114.2,
            radius_m=30.0, fix_count=3, build_id=build_id,
            build_lineage=[["presence", _PERSON, None]],
            unit=_UNIT, graph_id=stay_gid, kind="aggregate", basis="computed",
            state="live", writer="SqlMobilityStore", exposure="location",
            identities=[_PERSON],
            occurred_at=datetime.fromtimestamp(started_ms / 1000, UTC),
            asserted_at=datetime.fromtimestamp(ended_ms / 1000, UTC),
        ))
        if open_start_ms is not None:
            open_stay = Stay(
                _PERSON, _PERSON, _CIRCLE, open_start_ms, open_start_ms + open_dwell_ms,
                22.3, 114.2, 20.0, 2,
            )
            await conn.execute(sa.insert(ROLLUP_FOLD_STATE).values(
                build_id=build_id, subject_id=_PERSON, pos_recorded_ms=open_start_ms,
                pos_rank=0, pos_id=1, logical_now_ms=open_start_ms + open_dwell_ms,
                frontier_ts=ended_ms, window_fix_ids=[], open_stay=stay_to_json(open_stay),
            ))
    return build_id


async def test_presence_window_mark_raises_at_observation_time_and_cites_episode(
    engine: AsyncEngine,
) -> None:
    reg = _registration()
    fixes = PresenceStore(engine, registration=reg)
    health = SqlSourceHealthLog(engine, registration=reg)
    min_dwell_ms = 600_000
    gap_ms = int(AnalyticsConfig().health_max_poll_gap_seconds * 1000)
    t0 = _MS + 600_000
    t1 = t0 + 1_200_000
    elsewhere = t1 + 1_200_000
    t_open = t1 + 2_400_000
    await _seed_stay_build(
        engine, reg, started_ms=t0, ended_ms=t1, open_start_ms=t_open, open_dwell_ms=min_dwell_ms,
    )
    # An arrival is observed once the dwell has passed, a departure at the second fix elsewhere.
    for ts in (
        t0 - 300_000, t0, t0 + min_dwell_ms, t1, elsewhere, t_open, t_open + min_dwell_ms,
    ):
        await fixes.record_fix(fix=PresenceFix(
            _CIRCLE, _PERSON, ts, 22.3, 114.2, WireState.LIVE, ts, accuracy_m=10.0,
        ))
    poll_ms = t0 - 600_000
    while poll_ms <= t_open + min_dwell_ms + 300_000:
        await health.record(
            source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=poll_ms,
        )
        poll_ms += 300_000
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id=_PERSON, state="live", at_ms=t0 - 600_000,
            recorded_at=datetime.fromtimestamp((t0 - 600_000) / 1000, UTC),
        ))
        await mark_presence_events(
            conn, reg, unit=_UNIT, members=(_PERSON,),
            since_ms=_MS, until_ms=t_open + min_dwell_ms + 300_000,
            gap_ms=gap_ms,
            radius_m=120, min_dwell_ms=min_dwell_ms,
        )
    raised = [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"]
    assert {(s.cues, int(s.eligible_at.timestamp() * 1000)) for s in raised} == {
        (("stay_began",), t0 + min_dwell_ms),
        (("stay_ended",), t_open),
        (("stay_began",), t_open + min_dwell_ms),
    }
    async with engine.connect() as conn:
        cited = (await conn.execute(sa.select(EDGE.c.dst_id).where(
            EDGE.c.unit == _UNIT, EDGE.c.type == "cites", EDGE.c.writer == "SqlMobilityStore",
        ))).scalars().all()
    assert len(cited) == 2

    # Wiping stimuli and re-marking existing presence_event rows still uses observation time,
    # and an adjacent window starting after `t1` still catches the departure at `t_open`.
    await _clear_stimuli(engine)
    async with engine.begin() as conn:
        await mark_presence_events(
            conn, reg, unit=_UNIT, members=(_PERSON,),
            since_ms=t1 + 60_000, until_ms=t_open + 60_000,
            gap_ms=gap_ms,
            radius_m=120, min_dwell_ms=min_dwell_ms,
        )
    adj = [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"]
    assert [(s.cues, int(s.eligible_at.timestamp() * 1000)) for s in adj] == [
        (("stay_ended",), t_open),
    ]


async def test_open_stay_below_min_dwell_raises_no_presence_stimulus(engine: AsyncEngine) -> None:
    reg = _registration()
    fixes = PresenceStore(engine, registration=reg)
    health = SqlSourceHealthLog(engine, registration=reg)
    min_dwell_ms = 600_000
    gap_ms = int(AnalyticsConfig().health_max_poll_gap_seconds * 1000)
    t0 = _MS - 3_600_000
    t1 = t0 + 900_000
    t_open = _MS + 600_000
    await _seed_stay_build(
        engine, reg, started_ms=t0, ended_ms=t1, open_start_ms=t_open, open_dwell_ms=60_000,
    )
    for ts in (
        t0, t0 + min_dwell_ms, t1, t1 + 300_000, t1 + 360_000, t_open, t_open + 60_000,
    ):
        await fixes.record_fix(fix=PresenceFix(
            _CIRCLE, _PERSON, ts, 22.3, 114.2, WireState.LIVE, ts, accuracy_m=10.0,
        ))
    for poll_ms in (t1 + 360_000, _MS, t_open + 120_000):
        await health.record(
            source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=poll_ms,
        )
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id=_PERSON, state="live", at_ms=t0,
            recorded_at=datetime.fromtimestamp(t0 / 1000, UTC),
        ))
        mark = await mark_presence_events(
            conn, reg, unit=_UNIT, members=(_PERSON,),
            since_ms=_MS, until_ms=t_open + 300_000, gap_ms=gap_ms,
            radius_m=120, min_dwell_ms=min_dwell_ms,
        )
    assert mark.count == 0 and not mark.not_replayed
    assert [
        s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"
    ] == []


async def test_presence_window_marks_pre_collection_not_replayed_and_defers_missing_person_state(
    engine: AsyncEngine,
) -> None:
    reg = _registration()
    fixes = PresenceStore(engine, registration=reg)
    health = SqlSourceHealthLog(engine, registration=reg)
    min_dwell_ms = 600_000
    t0 = _MS + 600_000
    t1 = t0 + min_dwell_ms
    until = datetime.fromtimestamp((t1 + 120_000) / 1000, UTC)
    await _seed_stay_build(engine, reg, started_ms=t0, ended_ms=t1)
    for ts in (t0, t1, t1 + 60_000, t1 + 90_000):
        await fixes.record_fix(fix=PresenceFix(
            _CIRCLE, _PERSON, ts, 22.3, 114.2, WireState.LIVE, ts, accuracy_m=10.0,
        ))
    rooms, people = _scope()

    # No polls and no member-state rows: collection has not started -> not_replayed, no error.
    before_polls = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert before_polls.counts["presence_event"] == 0
    assert before_polls.not_replayed == ("aggregate_crossing", "absence", "presence_event")

    # Polls exist, but still no presence_member_state for the circle -> still not_replayed.
    await health.record(
        source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=t0,
    )
    await _stamp_health_recorded(engine)
    before_state = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert before_state.counts["presence_event"] == 0
    assert before_state.not_replayed == ("aggregate_crossing", "absence", "presence_event")
    async with engine.connect() as conn:
        prior = (await conn.execute(sa.select(PRESENCE_EVENT.c.source_healthy))).scalars().all()
    assert prior == []
    assert [
        s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"
    ] == []

    # Once collection has started for the circle (another person has state), a person lacking
    # state is decided by production's _proof / coverage_healthy: unhealthy, no event, no error.
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id="other-person", state="live", at_ms=t0 - 60_000,
            recorded_at=datetime.fromtimestamp((t0 - 60_000) / 1000, UTC),
        ))
    after_collection = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert after_collection.counts["presence_event"] == 0
    assert after_collection.not_replayed == ("aggregate_crossing", "absence")
    async with engine.connect() as conn:
        events = (await conn.execute(sa.select(PRESENCE_EVENT.c.source_healthy))).scalars().all()
    assert events == [False, False]
    assert [
        s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"
    ] == []


async def test_presence_window_leaves_a_departure_until_the_fix_that_shows_it_is_recorded(
    engine: AsyncEngine,
) -> None:
    reg = _registration()
    fixes = PresenceStore(engine, registration=reg)
    health = SqlSourceHealthLog(engine, registration=reg)
    min_dwell_ms = 600_000
    t0 = _MS + 600_000
    t1 = t0 + min_dwell_ms
    until_ms = t1 + 600_000
    late_ms = until_ms + 300_000
    await _seed_stay_build(engine, reg, started_ms=t0, ended_ms=t1)
    # The second fix elsewhere describes a time inside the window and is recorded after it.
    for ts, recorded in (
        (t0 - 300_000, t0 - 300_000), (t0, t0), (t1, t1),
        (t1 + 300_000, t1 + 300_000), (t1 + 360_000, late_ms),
    ):
        await fixes.record_fix(fix=PresenceFix(
            _CIRCLE, _PERSON, ts, 22.3, 114.2, WireState.LIVE, recorded, accuracy_m=10.0,
        ))
    for poll_ms in range(t0 - 600_000, late_ms + 1, 300_000):
        await health.record(
            source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=poll_ms,
        )
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id=_PERSON, state="live", at_ms=t0 - 600_000,
            recorded_at=datetime.fromtimestamp((t0 - 600_000) / 1000, UTC),
        ))

    async def raised(since_ms: int, until_ms: int) -> set[tuple[tuple[str, ...], int]]:
        await _clear_stimuli(engine)
        async with engine.begin() as conn:
            await mark_presence_events(
                conn, reg, unit=_UNIT, members=(_PERSON,), since_ms=since_ms, until_ms=until_ms,
                gap_ms=int(AnalyticsConfig().health_max_poll_gap_seconds * 1000),
                radius_m=120, min_dwell_ms=min_dwell_ms,
            )
        return {
            (s.cues, int(s.eligible_at.timestamp() * 1000))
            for s in await SqlGraphStimuli(engine).read(_UNIT) if s.kind == "presence_change"
        }

    assert await raised(_MS, until_ms) == {(("stay_began",), t1)}
    assert await raised(until_ms, late_ms) == {(("stay_ended",), late_ms)}


async def test_later_removal_and_dependency_do_not_leak_into_earlier_window_stimuli(
    engine: AsyncEngine,
) -> None:
    since = _AT
    until = _AT + timedelta(minutes=5)
    t_early = _AT + timedelta(minutes=1)
    t_late = _AT + timedelta(minutes=3)
    reg = _registration(clock=lambda: t_early)
    social = SocialItemWrites(engine, registration=reg)
    await social.insert_item(
        SocialItem(
            "instagram", "post-removed-later", "acct", "post", t_early,
            expires_at=None, caption="Coffee", alt_text=None, media=(),
        ),
        person=_PERSON, origin="poll", seen_at=t_early,
    )
    async with engine.begin() as conn:
        await conn.execute(sa.insert(SOCIAL_PERCEPTION).values(
            network="instagram", item_id="post-removed-later", person=_PERSON, units=[_UNIT],
            origin="poll", outcome="ok", calls=1, at=t_early + timedelta(seconds=5),
            recorded_at=t_early + timedelta(seconds=5),
        ))
        await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
            network="instagram", item_id="post-removed-later",
            source_state="hidden", occurred_at=t_late, recorded_at=t_late,
        ))
        # Seed a claim, an earlier dispute, and a dependency edge asserted AFTER the dispute.
        for gid, tbl, kind in (
            ("claim-base", "claim", "claim"),
            ("claim-dep", "claim", "claim"),
            ("disp-1", "dispute", "item"),
            ("edge-late", "edge", "edge"),
        ):
            await conn.execute(sa.insert(REGISTRY).values(
                id=gid, unit=_UNIT, kind=kind, table_name=tbl,
            ))
        for cid in ("claim-base", "claim-dep"):
            await conn.execute(sa.insert(CLAIM).values(
                id=cid, unit=_UNIT, kind="claim", basis="inferred", reasoning="deduced",
                confidence="high", state="live", writer="test", exposure="internal",
                origin_room=_ROOM, asserted_at=since, part="fact", content={"text": "x"},
            ))
        await conn.execute(sa.insert(DISPUTE).values(
            id=1, graph_id="disp-1", unit=_UNIT, kind="item", basis="observed",
            state="live", writer="test", exposure="internal", origin_room=_ROOM,
            claim_id="claim-base", author=_PERSON,
            occurred_at=t_early, asserted_at=t_early,
        ))
        await conn.execute(sa.insert(EDGE).values(
            id="edge-late", unit=_UNIT, kind="edge", basis="observed", state="live",
            writer="test", exposure="internal", src_id="claim-dep", dst_id="claim-base",
            type="rests_on", asserted_at=t_late,
        ))

    await _clear_stimuli(engine)
    rooms, people = _scope()
    marked = await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert marked.not_replayed == ("aggregate_crossing", "absence", "presence_event")
    assert "aggregate_crossing" not in marked.counts
    assert "absence" not in marked.counts
    raised = await SqlGraphStimuli(engine).read(_UNIT)
    assert not any(s.kind in {"aggregate_crossing", "absence"} for s in raised)
    assert any(s.source == "social_item" and s.occurrence == "media_reading" for s in raised)
    assert any(s.source == "dispute" and s.kind == "new_item" for s in raised)
    assert not any(s.kind == "dependency" for s in raised)


def test_subject_analytics_scope_does_not_add_members_to_open_rooms() -> None:
    open_room = Conversation(
        platform="signal", ids=frozenset({"open-room"}), persons=None,
        primary_id="open-room", unit=_UNIT,
    )
    policy = Policy(conversations=(open_room,))
    persons = Persons(by_person={_PERSON: PersonRef(person_id=_PERSON, name="M")}, index={})
    subject = SimpleNamespace(
        unit=_UNIT,
        deps=SimpleNamespace(config_reload=SimpleNamespace(policy=policy), persons=persons),
    )
    unit_rooms, _people = _subject_analytics_scope(subject)
    assert unit_rooms.members == ()


def test_the_window_knows_every_kind_of_item_there_is() -> None:
    """A kind that is new to Nora is sorted here, not found out by a run."""
    assert set(ITEM_SOURCES) == _KNOWN_ITEM_SOURCES
    assert not [source for source in _NON_STIMULATING_SOURCES if stimulates_graph_item(source)]


async def test_what_was_played_wakes_when_it_was_seen_and_a_first_listing_never(
    engine: AsyncEngine,
) -> None:
    seen, played = _AT + timedelta(minutes=2), _AT - timedelta(days=1)
    store = SqlActivityStore(engine, _registration(clock=lambda: seen))
    for key in ("first", "second"):
        await store.record(ActivityObservation(
            "signal", _AUTHOR, seen, "observed",
            milestones=(Milestone("unlock", key, "Generated badge"),)))
    async with engine.begin() as conn:
        e = ACTIVITY_EVENT.c
        first = await conn.scalar(sa.select(sa.func.min(e.id)))
        await conn.execute(sa.update(ACTIVITY_EVENT).values(occurred_at=played))
        await conn.execute(sa.update(ACTIVITY_EVENT).where(e.id == first).values(stimulates=False))
        listed = await conn.scalar(sa.select(e.graph_id).where(e.id == first))
    live = [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.graph_id != listed]
    assert [s.source for s in live] == ["activity_event"]
    await _clear_stimuli(engine)
    rooms, people = _scope()
    for since, until, count in (
        (_AT - timedelta(days=2), _AT, 0), (_AT, _AT + timedelta(minutes=5), 1),
    ):
        marked = await mark_unit_window(
            engine, unit=_UNIT, since=since, until=until, registration=_registration(),
            self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
            unit_rooms=rooms, people=people)
        assert marked.counts["activity_event"] == count
    assert list(await SqlGraphStimuli(engine).read(_UNIT)) == live


async def test_window_mark_fails_closed_on_unknown_item_source(engine: AsyncEngine) -> None:
    reg = _registration()
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="item:unknown-1", unit=_UNIT, kind="item", table_name="unknown_future_table",
        ))
    rooms, people = _scope()
    with pytest.raises(EvidenceError, match="unknown_future_table"):
        await mark_unit_window(
            engine, unit=_UNIT, since=_AT, until=_AT + timedelta(minutes=1), registration=reg,
            self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
            unit_rooms=rooms, people=people,
        )


async def test_presence_collection_gate_rejects_submillisecond_post_until_recorded_at(
    engine: AsyncEngine,
) -> None:
    reg = _registration()
    fixes = PresenceStore(engine, registration=reg)
    health = SqlSourceHealthLog(engine, registration=reg)
    min_dwell_ms = 600_000
    t0 = _MS + 600_000
    t1 = t0 + min_dwell_ms
    until = datetime.fromtimestamp((t1 + 120_000) / 1000, UTC)
    after_us = until + timedelta(microseconds=500)
    await _seed_stay_build(engine, reg, started_ms=t0, ended_ms=t1)
    for ts in (t0, t1, t1 + 60_000):
        await fixes.record_fix(fix=PresenceFix(
            _CIRCLE, _PERSON, ts, 22.3, 114.2, WireState.LIVE, ts, accuracy_m=10.0,
        ))
    rooms, people = _scope()

    # Poll recorded on time, member state recorded 500 us after until -> rejected.
    await health.record(source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=t0)
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id=_PERSON, state="live", at_ms=t0,
            recorded_at=after_us,
        ))
    late_state = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert late_state.counts["presence_event"] == 0
    assert late_state.not_replayed == ("aggregate_crossing", "absence", "presence_event")

    # Member state on time, poll recorded 500 us after until -> also rejected.
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE presence_member_state SET recorded_at = to_timestamp(:ts / 1000.0)",
        ), {"ts": t0})
        await conn.execute(sa.text(
            "UPDATE source_health SET recorded_at = :late",
        ), {"late": after_us})
    late_poll = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert late_poll.counts["presence_event"] == 0
    assert late_poll.not_replayed == ("aggregate_crossing", "absence", "presence_event")


async def test_configured_circle_with_no_rollup_build_runs_collection_check(
    engine: AsyncEngine,
) -> None:
    reg = _registration()
    health = SqlSourceHealthLog(engine, registration=reg)
    until = _AT + timedelta(minutes=5)
    rooms, people = _scope()

    # No rollup build, no polls, no member state -> not_replayed includes presence_event.
    uncollected = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert uncollected.counts["presence_event"] == 0
    assert uncollected.not_replayed == ("aggregate_crossing", "absence", "presence_event")

    # Once both polls and member state exist by until, no rollup build -> presence_event replayed.
    await health.record(source="presence", scope=_CIRCLE, event="poll", outcome="ok", at_ms=_MS)
    await _stamp_health_recorded(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
            circle_id=_CIRCLE, person_id=_PERSON, state="live", at_ms=_MS,
            recorded_at=_AT,
        ))
    collected = await mark_unit_window(
        engine, unit=_UNIT, since=_AT, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    assert collected.counts["presence_event"] == 0
    assert collected.not_replayed == ("aggregate_crossing", "absence")
