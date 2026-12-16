"""Replay uses the shared wake runner with historical read and write bounds."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.domain.lineage import LiveRoom
from nora.domain.models import PersonRef
from nora.domain.presence import PresenceFix, WireState
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    FORGET_REQUEST,
    REGISTRY,
)
from nora.infra.sql.schema import ROLLUP_COLOCATION
from nora.location.adapters.selected_presence import SelectedPresenceStore
from nora.memory import (
    WakeClaim,
    WakeClosed,
    WakeGroup,
)
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.persons import Life360Membership
from nora.policy import Policy
from nora.testing.fakes import FakeRosterSource
from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL, PASS, _rows, _service
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_pass_anchors import NOW, pointers
from tests.infra.test_retrieval_scope import AT, DM, OTHER, OTHER_ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import PERSON as AUTHOR
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_gatherings import _gathering_build, _gathering_post, _gathering_spans
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    observation,
    runner,
)

_THEN = datetime(2024, 5, 2, tzinfo=UTC)
_COMPANION = "fixture-gathering-companion"
_COMPANION_NAME = "Fixture gathering companion"


async def _gathering_with_peer(scenario):
    scenario.persons = replace(
        scenario.persons,
        by_person={
            **scenario.persons.by_person, _COMPANION: PersonRef(_COMPANION, _COMPANION_NAME),
        },
        life360=tuple(Life360Membership(person, f"member-{person}", "fixture-circle")
                      for person in (AUTHOR, OTHER, _COMPANION)),
    )
    rooms = tuple(replace(room, location=True) for room in scenario.policy.rooms())
    scenario.policy = Policy(rooms)
    await pointers(scenario)
    await scenario.entity("gathering-peer-pointer", pointer_kind="identity", pointer_ref=_COMPANION)
    await scenario.social("gathering-peer-post", _COMPANION)
    await write_edge(scenario, "gathering-peer-post", "gathering-peer-pointer", "about")
    return await _gathering_post(scenario, "gathering-author-post")


async def _gathering_wake(scenario, post, *, direct, historical):
    access = IdentityAccess.for_files(scenario.persons, scenario.policy)
    lineage = LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles_from_persons(scenario.persons),
    )
    reading = (ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))) if direct else
               ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
    group = WakeGroup(UNIT, f"signal:{DM}") if direct else GROUP
    anchors = await SqlPassAnchors(scenario.engine, access, lineage).build(
        declaration("wake"), WakeInput((post,)), PassScope(reading, UNIT), NOW,
        ceiling=NOW if historical else None,
    )
    assert anchors.cause is None
    model = WakeModel([])
    roster = FakeRosterSource(groups={DM: (frozenset({DM}),)}) if direct else None
    run = runner(scenario, model, replaying=historical, roster=roster)
    assert isinstance(await run.run(WakeClaim(group, (post,), NOW, "settled")), WakeClosed)
    related = _prompt_blocks(model).findtext("connected_records") or ""
    assert post.graph_id in model.prompt()
    return anchors, related


@pytest.mark.parametrize("reason", ["old", "forgotten", "foreign", "excluded"])
@pytest.mark.parametrize("historical", [False, True], ids=["live", "at-clock"])
@pytest.mark.parametrize("direct", [False, True], ids=["unit", "direct"])
async def test_only_a_visible_gathering_brings_its_companion(scenario, reason, historical, direct):
    post = await _gathering_with_peer(scenario)
    build = await _gathering_build(scenario)
    recent = AT - timedelta(minutes=10)
    await _gathering_spans(scenario, build, "visible-gathering", (AUTHOR, OTHER), recent)
    start = AT - (timedelta(days=370) if reason == "old" else timedelta(hours=3))
    key = f"{reason}-gathering"
    stays = await _gathering_spans(
        scenario, build, key, (AUTHOR, _COMPANION), start,
        unit="fixture-other-unit" if reason == "foreign" else UNIT,
    )
    if reason == "forgotten":
        before, related = await _gathering_wake(
            scenario, post, historical=historical, direct=direct,
        )
        assert key in before.anchors.graph_ids and stays[0] in before.anchors.graph_ids
        assert "gathering-peer-post" in related
    async with scenario.engine.begin() as conn:
        if reason == "forgotten":
            await conn.execute(sa.insert(REGISTRY).values(
                id="gathering-forget", unit=UNIT, kind="item",
            ))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="gathering-forget", unit=UNIT, author=AUTHOR, targets=[key, *stays],
                delete_now=False, asserted_at=NOW + timedelta(minutes=1),
            ))
        if reason == "excluded":
            await conn.execute(sa.update(ROLLUP_COLOCATION).where(
                ROLLUP_COLOCATION.c.graph_id == key,
            ).values(excluded_identities=[AUTHOR]))

    anchors, related = await _gathering_wake(scenario, post, historical=historical, direct=direct)
    if reason != "forgotten":
        assert "aggregate: visible-gathering |" in related, anchors.anchors.graph_ids
    allowed = reason == "excluded" and not direct
    assert ("gathering-peer-post" in related) is allowed
    assert (key in anchors.anchors.graph_ids) is allowed
    assert (f"aggregate: {key} |" in related) is allowed
    assert ("gathering-peer-pointer" in anchors.anchors.graph_ids) is allowed
    assert (_COMPANION in anchors.names) is allowed
    assert (_COMPANION_NAME in related) is allowed
    if reason != "excluded":
        assert not set(stays).intersection(anchors.anchors.graph_ids)
        assert all(f"aggregate: {stay} |" not in related for stay in stays)


async def test_a_gathering_uses_the_episodes_open_at_the_wake_clock(scenario):
    post = await _gathering_with_peer(scenario)
    build = await _gathering_build(scenario)
    retired = await _gathering_build(scenario, status="superseded")
    start, end = AT - timedelta(minutes=10), NOW + timedelta(minutes=10)
    people = (AUTHOR, _COMPANION)
    await _gathering_spans(scenario, build, "unfinished-then", people, start, end)
    await _gathering_spans(scenario, build, "future-gathering", people, end)
    await _gathering_spans(scenario, retired, "retired-gathering", people, start)

    _, live = await _gathering_wake(scenario, post, historical=False, direct=False)
    anchors, history = await _gathering_wake(scenario, post, historical=True, direct=False)
    for key in ("unfinished-then", "unfinished-then-stay-0"):
        [closed] = [line for line in live.splitlines() if line.startswith(f"aggregate: {key} |")]
        [opened] = [line for line in history.splitlines() if line.startswith(f"aggregate: {key} |")]
        assert "open since" not in closed
        assert "open since" in opened
    assert _COMPANION_NAME in history and "gathering-peer-post" in history
    assert "future-gathering" not in history and "retired-gathering" not in history
    assert not any(key.startswith(("future-gathering", "retired-gathering"))
                   for key in anchors.anchors.graph_ids)


async def test_the_live_wake_on_a_replay_clock_sees_episodes_as_they_stood(scenario):
    """A backfill runs the live wake on a copy that already holds the rest of the day."""
    post = await _gathering_with_peer(scenario)
    build = await _gathering_build(scenario)
    start, end = AT - timedelta(minutes=10), NOW + timedelta(minutes=10)
    await _gathering_spans(scenario, build, "unfinished-then", (AUTHOR, _COMPANION), start, end)
    await _gathering_spans(scenario, build, "future-gathering", (AUTHOR, _COMPANION), end)
    for replaying in (False, True):
        model = WakeModel([])
        run = runner(scenario, model, replaying=replaying)
        assert isinstance(await run.run(WakeClaim(GROUP, (post,), NOW, "settled")), WakeClosed)
        related = _prompt_blocks(model).findtext("connected_records") or ""
        [line] = [row for row in related.splitlines()
                  if row.startswith("aggregate: unfinished-then |")]
        assert ("open since" in line) is replaying
    assert "future-gathering" not in related


async def test_live_admission_uses_database_time(engine):
    async with engine.connect() as conn:
        before = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    [outcome] = (await _service(engine).admit((CLAIM_PROPOSAL,), PASS, ("item-1",))).outcomes
    assert outcome == Stored(CLAIM_PROPOSAL.id)
    row = (await _rows(engine, CLAIM))[CLAIM_PROPOSAL.id]
    async with engine.connect() as conn:
        after = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    assert before <= row["asserted_at"] <= after
    assert row["occurred_at"] is None


async def test_source_ceiling_hides_future_items_without_marking_a_limit(scenario):
    from datetime import timedelta

    from nora.memory.domain.pass_declarations import declaration
    from nora.memory.domain.retrieval import RetrievalAnchors
    from tests.infra.test_clock_projection import _build, _stay
    from tests.infra.test_retrieval_scope import AT, READ

    await scenario.item("before", at=AT - timedelta(seconds=1))
    await scenario.item("at")
    await scenario.item("after", at=AT + timedelta(seconds=1))
    # Open at AT, labelled with no version held then: only a clock changes how it reads.
    end = AT + timedelta(hours=1)
    await _stay(scenario, await _build(scenario), "stay", AT - timedelta(minutes=5), end, "Pier")
    service = scenario.service()
    anchors = RetrievalAnchors(graph_ids=("before", "at", "after"))
    live = await service.retrieve(READ, anchors, declaration("wake").bounds(AT))
    replay = await service.retrieve(
        READ, anchors, declaration("wake").bounds(AT, clock=AT),
    )
    stays = [
        [(row.valid_to, row.content) for row in result.rows]
        for result in [await service.retrieve(READ, RetrievalAnchors(graph_ids=("stay",)), bounds)
                       for bounds in (declaration("wake").bounds(AT),
                                      declaration("wake").bounds(AT, clock=AT))]
    ]

    assert tuple(row.graph_id for row in live.rows) == ("before", "at")
    assert (live.status, live.limits) == ("partial", ("time_window",))
    assert tuple(row.graph_id for row in replay.rows) == ("before", "at")
    assert (replay.status, replay.limits) == ("ok", ())
    assert stays == [
        [(end, {"kind": "stay", "place_label": "Pier", "address": None})],
        [(None, {"kind": "stay"})],
    ]


async def test_unit_wake_members_show_only_recent_fixes_known_at_the_pass(scenario):
    now = AT.replace(hour=18, minute=48)
    at = now - timedelta(minutes=1)
    circle = "fixture-wake-circle"
    persons = replace(scenario.persons, life360=(
        Life360Membership(AUTHOR, "fixture-member-1", circle),
        Life360Membership(OTHER, "fixture-member-2", circle),
    ))
    access = IdentityAccess(file_persons=persons, file_policy=scenario.policy)
    positions = SelectedPresenceStore(scenario.engine, access=access)
    for person_id, minutes, recorded_minutes, address in (
        (AUTHOR, -28, -27, "Generated Orchard Lane"),
        (AUTHOR, -8, 2, "Generated Late Lane"),
        (AUTHOR, 1, -1, "Generated Future Lane"),
        (OTHER, -361, -360, "Generated Stale Lane"),
    ):
        fix = PresenceFix(
            circle, person_id, int((now + timedelta(minutes=minutes)).timestamp() * 1000),
            1.0, 2.0, WireState.LIVE,
            int((now + timedelta(minutes=recorded_minutes)).timestamp() * 1000), address=address,
        )
        assert await positions.record_fix(fix=fix)
    await scenario.item("author-at-wake", at=at, created_at=at.isoformat())
    await scenario.item("other-at-wake", room=OTHER_ROOM, person=OTHER,
                        at=at, created_at=at.isoformat())
    batch = WakeClaim(GROUP, (
        replace(observation("author-at-wake"), eligible_at=at),
        replace(observation("other-at-wake"), eligible_at=at, room=OTHER_ROOM, identity=OTHER),
    ), now, "settled")
    scenario.persons = persons
    model = WakeModel([])
    outcome = await runner(scenario, model, positions=positions, replaying=True).run(batch)
    assert isinstance(outcome, WakeClosed)
    members = model.prompt().partition("<members")[2].partition("</members>")[0]
    assert f'<last_seen person="{AUTHOR}" at="2026-11-02 Mon 02:20 (28m ago)' in members
    assert 'address="Generated Orchard Lane"' in members
    assert members.count("<last_seen ") == 1
