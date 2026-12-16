"""Replay uses the shared wake runner with historical read and write bounds."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.app.composition_wake_history import replay_wake_rooms
from nora.domain.lineage import LiveRoom
from nora.domain.models import PersonRef
from nora.domain.presence import PresenceFix, WireState
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    FORGET_REQUEST,
    GRAPH_STIMULUS,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.schema import ROLLUP_COLOCATION
from nora.location.adapters.selected_presence import SelectedPresenceStore
from nora.memory import (
    ActRefused,
    Refusal,
    WakeClaim,
    WakeClosed,
    WakeGroup,
    declare_act,
    parse_intention_operation,
)
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.app.act_scope import active_act_authority
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import Revise
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.wire import WAKE_HISTORY_TOOLS
from nora.persons import Life360Membership
from nora.policy import Policy
from nora.testing.fakes import FakeRosterSource
from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL, PASS, PERSON, _rows, _service
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_pass_anchors import NOW, pointers
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_retrieval_scope import AT, DM, OTHER, OTHER_ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import PERSON as AUTHOR
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_gatherings import _gathering_build, _gathering_post, _gathering_spans
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    claim,
    observation,
    runner,
)

_THEN = datetime(2024, 5, 2, tzinfo=UTC)
HISTORICAL = replace(PASS, occasion="wake_history", clock=_THEN, ceiling=_THEN)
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
    occasion = "wake_history" if historical else "wake"
    anchors = await SqlPassAnchors(scenario.engine, access, lineage).build(
        declaration(occasion), WakeInput((post,)), PassScope(reading, UNIT), NOW,
        ceiling=NOW if historical else None,
    )
    assert anchors.cause is None
    model = WakeModel([])
    roster = FakeRosterSource(groups={DM: (frozenset({DM}),)}) if direct else None
    run = runner(scenario, model, occasion=occasion, roster=roster)
    assert isinstance(await run.run(WakeClaim(group, (post,), NOW, "settled")), WakeClosed)
    related = _prompt_blocks(model).findtext("related") or ""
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
        related = _prompt_blocks(model).findtext("related") or ""
        [line] = [row for row in related.splitlines()
                  if row.startswith("aggregate: unfinished-then |")]
        assert ("open since" in line) is replaying
    assert "future-gathering" not in related


async def test_history_admits_understanding_and_stamps_its_evidence_clock(engine):
    await SqlCognitiveGraph(engine).create(ENTITY, {
        "id": "person-fixture", "unit": PASS.unit, "kind": "entity", "basis": "computed",
        "state": "admitted", "writer": "fixture", "exposure": "internal",
        "name": PERSON.name, "pointer_kind": "identity", "pointer_ref": PERSON.person_id,
    })
    [outcome] = (await _service(engine).admit(
        (replace(CLAIM_PROPOSAL, scope=replace(CLAIM_PROPOSAL.scope,
                                               identities=(PERSON.person_id,))),),
        HISTORICAL, ("item-1",),
    )).outcomes
    assert outcome == Stored(CLAIM_PROPOSAL.id)
    row = (await _rows(engine, CLAIM))[CLAIM_PROPOSAL.id]
    assert row["occasion"] == "wake_history"
    assert row["asserted_at"] == row["occurred_at"] == HISTORICAL.clock
    edges = (await _rows(engine, EDGE)).values()
    assert {edge["type"] for edge in edges} == {"cites", "about"}
    assert all(edge["asserted_at"] == edge["occurred_at"] == HISTORICAL.clock for edge in edges)


async def test_history_refuses_an_intention_open_and_a_lesson(engine):
    intention = parse_intention_operation(opening(), HISTORICAL)
    assert not isinstance(intention, Refusal)
    lesson = replace(CLAIM_PROPOSAL, part="lesson")
    result = await _service(engine).admit((intention, lesson), HISTORICAL, ("item-1",))
    assert result.outcomes == (Refusal("occasion_basis", "basis"), Refusal("occasion_part", "part"))
    assert not await _rows(engine, CLAIM)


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


@pytest.mark.parametrize("context,queued", [(HISTORICAL, False), (PASS, True)])
async def test_only_live_admission_queues_dependents(engine, context, queued):
    service = _service(engine)
    dependent = replace(CLAIM_PROPOSAL, id="dependent")
    initial = await service.admit((CLAIM_PROPOSAL, dependent), context, ("item-1",))
    assert all(isinstance(outcome, Stored) for outcome in initial.outcomes)
    graph = SqlCognitiveGraph(engine)
    await graph.create(EDGE, {
        "id": "dependent-edge", "unit": context.unit, "kind": "edge", "basis": "inferred",
        "state": "live", "writer": "fixture", "type": "draws_on",
        "exposure": "internal", "reasoning": "deduced", "confidence": "high",
        "src_id": dependent.id, "dst_id": CLAIM_PROPOSAL.id,
    })
    revision = Revise(base=CLAIM_PROPOSAL.id, replacement=replace(CLAIM_PROPOSAL, id="revision"))
    result = await service.admit((revision,), context, ("item-1", CLAIM_PROPOSAL.id))
    assert result.outcomes == (Stored("revision", base=CLAIM_PROPOSAL.id),)
    async with engine.connect() as conn:
        ids = tuple(await conn.scalars(sa.select(GRAPH_STIMULUS.c.revision_id).where(
            GRAPH_STIMULUS.c.kind == "dependency",
        )))
    assert ids == (("revision",) if queued else ())


async def test_history_surface_refuses_acts_and_offers_only_reads_and_proposal(scenario):
    await scenario.item("observed")

    def observe():
        authority = active_act_authority()
        assert authority is not None
        with pytest.raises(ActRefused, match="non_engagement_pass"):
            declare_act("platform.reply", "fixture-room", event="fixture", authority=authority)

    model = WakeModel([], observe)
    replay = runner(scenario, model, occasion="wake_history", offered=WAKE_HISTORY_TOOLS)
    assert isinstance(await replay.run(claim(observation("observed"))), WakeClosed)
    assert model.tools == {"graph_propose", "graph_read", "graph_search"}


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
        READ, anchors, declaration("wake_history").bounds(AT, clock=AT),
    )
    stays = [
        [(row.valid_to, row.content) for row in result.rows]
        for result in [await service.retrieve(READ, RetrievalAnchors(graph_ids=("stay",)), bounds)
                       for bounds in (declaration("wake").bounds(AT),
                                      declaration("wake_history").bounds(AT, clock=AT))]
    ]

    assert tuple(row.graph_id for row in live.rows) == ("before", "at")
    assert (live.status, live.limits) == ("partial", ("time_window",))
    assert tuple(row.graph_id for row in replay.rows) == ("before", "at")
    assert (replay.status, replay.limits) == ("ok", ())
    assert stays == [
        [(end, {"kind": "stay", "place_label": "Pier", "address": None})],
        [(None, {"kind": "stay"})],
    ]


async def test_replay_runs_in_source_time_and_reads_earlier_understanding_only(scenario):
    from datetime import timedelta

    from nora.app.graph_replay import GraphReplay
    from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM, INTENTION, NORA_ACT
    from nora.testing.scripted_agent import ScriptedTurn
    from tests.infra.test_graph_propose import claim_payload
    from tests.infra.test_replay_receipt import ScriptedReplay, receipts
    from tests.infra.test_retrieval_scope import AT, UNIT

    later = AT + timedelta(seconds=4)
    await scenario.item("later", at=later)
    await scenario.item("observed-source")
    await scenario.item("future", at=later + timedelta(seconds=1))
    proposal = ScriptedTurn(tool_calls=[
        ("graph_propose", {"operations": [claim_payload()]}),
    ])
    check = ScriptedTurn(tool_calls=[
        ("graph_read", {"id": "observed-source"}),
        ("graph_read", {"id": "future"}),
    ])
    model = ScriptedReplay(scenario, [([proposal], 4), ([check], 5)])
    await bootstrap_ready(scenario.engine)
    report = await GraphReplay(receipts(scenario), 1).run(UNIT, later, model)
    assert report.closed == 2 and report.failed is None
    assert [batch.claimed for batch in model.calls] == [AT, later]
    assert [batch.stimuli[0].graph_id for batch in model.calls] == ["observed-source", "later"]

    async with scenario.engine.connect() as conn:
        [(claim_id, part, asserted)] = (await conn.execute(sa.select(
            CLAIM.c.id, CLAIM.c.part, CLAIM.c.asserted_at,
        ).where(CLAIM.c.occasion == "wake_history"))).all()
        for table in (GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM, INTENTION, NORA_ACT):
            assert await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0
    assert part == "fact" and asserted == AT
    results = [
        part["toolResult"] for message in model.models[1].seen[-1]
        for part in message["content"] if "toolResult" in part
    ]
    assert len(results) == 2
    assert "Generated fact" in str(results[0])
    assert claim_id not in str(results[0])
    assert "nothing_found" in str(results[1])


async def test_replay_ties_batch_by_id_and_a_complete_rerun_is_empty(scenario):
    from nora.app.graph_replay import GraphReplay
    from tests.infra.test_replay_receipt import ScriptedReplay, receipt_rows, receipts
    from tests.infra.test_retrieval_scope import AT, UNIT

    for id_ in ("c", "a", "b"):
        await scenario.item(f"tied-{id_}")
    await bootstrap_ready(scenario.engine)
    replay = GraphReplay(receipts(scenario), 2)
    scripted = ScriptedReplay(scenario, [([], 4), ([], 4)])
    report = await replay.run(UNIT, AT, scripted)
    assert report.closed == 2
    assert [tuple(s.graph_id for s in batch.stimuli) for batch in scripted.calls] == [
        ("tied-a", "tied-b"), ("tied-c",),
    ]
    assert all(batch.claimed == AT for batch in scripted.calls)
    before = await receipt_rows(scenario)
    no_calls = ScriptedReplay(scenario, [])
    report = await replay.run(UNIT, AT, no_calls)
    assert report.batches == () and report.closed == 0 and report.coverage.pending == ()
    assert no_calls.calls == []
    assert await receipt_rows(scenario) == before


async def test_inspect_lists_batches_without_building_a_model(scenario, monkeypatch, capsys):
    import json
    from contextlib import asynccontextmanager

    from nora.app import composition_wake_history
    from nora.app.graph_replay import _entry
    from tests.infra.test_replay_receipt import receipt_rows, receipts
    from tests.infra.test_retrieval_scope import AT, UNIT

    await scenario.item("queued")
    await bootstrap_ready(scenario.engine)

    @asynccontextmanager
    async def dependencies(cfg, *, inspect):
        assert inspect
        yield receipts(scenario), None, 2

    monkeypatch.setattr(composition_wake_history, "replay_dependencies", dependencies)
    assert await _entry([
        "--config", "config.example.toml", "--unit", UNIT, "--until", AT.isoformat(), "--inspect",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["batches"] == [{"clock": AT.isoformat(), "items": 1}]
    assert result["pending"] == 1
    assert not await receipt_rows(scenario)


async def test_message_and_media_coalesce_in_one_wake(scenario):
    from nora.app.graph_replay import GraphReplay
    from nora.infra.sql.media_items import write_media_items
    from tests.infra.test_media_items import blob, visual_message
    from tests.infra.test_replay_receipt import ScriptedReplay, receipt_rows, receipts
    from tests.infra.test_retrieval_scope import AT, UNIT

    async with scenario.engine.begin() as conn:
        message = await visual_message(conn, "photo-message", at=AT)
        await write_media_items(conn, message, (blob("photo-message"),))
        [media] = await conn.scalars(sa.select(MEDIA_ITEM.c.graph_id))
    await bootstrap_ready(scenario.engine)
    model = ScriptedReplay(scenario, [([], 4)])
    report = await GraphReplay(receipts(scenario), 80).run(UNIT, AT, model)
    assert (report.closed, report.failed) == (1, None)
    [wake] = model.calls
    expected = sorted(("photo-message", media))
    assert [stimulus.graph_id for stimulus in wake.stimuli] == expected
    [saved] = await receipt_rows(scenario)
    assert set(saved["inputs"]) == set(expected)


async def test_replay_wake_renders_the_live_blocks(scenario):
    import re

    from nora.access import IdentityAccess
    from nora.app.composition_wake_history import (
        REPLAY_PRESENCE_UNAVAILABLE_CAUSE,
        replay_wake_rooms,
    )
    from nora.memory import WakeClaim
    from tests.infra.test_retrieval_scope import AT
    from tests.infra.test_wake_claims import GROUP

    await scenario.item("floor-item", body="Recorded floor message", created_at=AT.isoformat())
    batch = WakeClaim(GROUP, (observation("floor-item"),), AT, "settled")

    live_model = WakeModel([])
    assert await runner(scenario, live_model).run(batch) == WakeClosed()

    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    replay_model = WakeModel([])
    replay_rooms = replay_wake_rooms(
        scenario.policy, access, scenario.engine, display_name="Nora",
    )
    assert isinstance(await runner(
        scenario, replay_model, occasion="wake_history", offered=WAKE_HISTORY_TOOLS,
        rooms=replay_rooms,
    ).run(batch), WakeClosed)

    floor_names = ("clock", "presence", "rooms", "members", "transcript", "documents", "reads")
    live_prompt = live_model.prompt()
    replay_prompt = replay_model.prompt()
    live_order = [
        name for name in re.findall(r"<([a-z_]+)(?:\s|>|/>)", live_prompt) if name in floor_names
    ]
    replay_order = [
        name for name in re.findall(r"<([a-z_]+)(?:\s|>|/>)", replay_prompt) if name in floor_names
    ]
    assert live_order == list(floor_names)
    assert replay_order == live_order
    presence_tag = re.search(r"(<presence\b[^>]*>)", replay_prompt)
    assert presence_tag is not None
    assert 'status="unavailable"' in presence_tag.group(1)
    assert f'cause="{REPLAY_PRESENCE_UNAVAILABLE_CAUSE}"' in presence_tag.group(1)
    documents_tag = re.search(r"<documents\b[^>]*>\s*(<room[^>]*>)", replay_prompt)
    assert documents_tag is not None and 'status="unavailable"' in documents_tag.group(1)
    # No roster snapshot covers AT: <members> fails closed as unavailable and the wake still runs.
    members_tag = re.search(r"<members\b[^>]*>\s*(<room[^>]*>)", replay_prompt)
    assert members_tag is not None and 'status="unavailable"' in members_tag.group(1)
    transcript = replay_prompt.split("<transcript", 1)[1].split("</transcript>", 1)[0]
    assert 'item="floor-item"' in transcript and "Recorded floor message" in transcript


async def test_replay_wake_shows_nothing_after_its_clock(scenario):
    from datetime import timedelta

    from nora.access import IdentityAccess
    from nora.app.composition_wake_history import replay_wake_rooms
    from nora.domain.ports import Roster
    from nora.infra.sql.room_roster import SqlRoomRosterStore
    from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES
    from nora.memory import WakeClaim
    from nora.persons import Persons
    from tests.infra.test_retrieval_scope import AT, OTHER, ROOM
    from tests.infra.test_retrieval_scope import PERSON as READER
    from tests.infra.test_wake_claims import GROUP

    later = AT + timedelta(seconds=10)
    earlier = AT - timedelta(days=1)
    await scenario.item(
        "before-clock", body="Recorded earlier message", at=earlier,
        created_at=earlier.isoformat(),
    )
    await scenario.item("at-clock", body="Message at wake clock", created_at=AT.isoformat())
    await scenario.item(
        "after-clock", body="Future message body", at=later, created_at=later.isoformat(),
    )
    async with scenario.engine.begin() as conn:
        msg_id = await conn.scalar(
            sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == "at-clock"),
        )
        await conn.execute(sa.insert(MESSAGE_EDIT).values(
            message_id=msg_id, ts=int(later.timestamp() * 1000),
            body="Future edit body", recorded_at=later,
        ))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=msg_id, sender_id="sender-del", ts=int(later.timestamp() * 1000),
        ))

    roster_store = SqlRoomRosterStore(scenario.engine)
    await roster_store.record(
        platform="signal", conversation_id=ROOM,
        roster=Roster(available=True, members=(frozenset({READER}),)),
        observed_at=AT - timedelta(minutes=1),
    )
    await roster_store.record(
        platform="signal", conversation_id=ROOM,
        roster=Roster(available=True, members=(frozenset({READER}), frozenset({OTHER}))),
        observed_at=later,
    )

    persons = Persons(
        scenario.persons.by_person,
        {**scenario.persons.index, ("signal", READER): READER, ("signal", OTHER): OTHER},
    )
    access = IdentityAccess(file_persons=persons, file_policy=scenario.policy)
    replay_model = WakeModel([])
    replay_rooms = replay_wake_rooms(
        scenario.policy, access, scenario.engine, display_name="Nora",
    )
    batch = WakeClaim(GROUP, (observation("at-clock"),), AT, "settled")
    assert isinstance(await runner(
        scenario, replay_model, occasion="wake_history", offered=WAKE_HISTORY_TOOLS,
        rooms=replay_rooms,
    ).run(batch), WakeClosed)

    prompt = replay_model.prompt()
    members = prompt.split("<members", 1)[1].split("</members>", 1)[0]
    transcript = prompt.split("<transcript", 1)[1].split("</transcript>", 1)[0]
    assert scenario.persons.by_person[READER].name in members
    assert scenario.persons.by_person[OTHER].name not in members
    earlier_row, at_clock_row = re.findall(r"<m [^>]*>[^<]+</m>", transcript)
    assert "Recorded earlier message" in earlier_row and ' item="' not in earlier_row
    assert "Message at wake clock" in at_clock_row and 'item="at-clock"' in at_clock_row
    assert "Future edit body" not in transcript
    assert "Future message body" not in transcript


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
    rooms = replay_wake_rooms(
        scenario.policy, access, scenario.engine, display_name="Nora", positions=positions,
    )
    scope, _ = await rooms.scope(batch)
    blocks, _ = await rooms.floor(batch, scope, batch.claimed)
    members = str(next(block for block in blocks if block.name == "members").body)
    assert f'<last_seen person="{AUTHOR}" at="2026-11-01 Sun 18:20' in members
    assert 'address="Generated Orchard Lane"' in members
    assert members.count("<last_seen ") == 1


async def test_replay_batches_the_unit_not_the_room(scenario):
    from datetime import timedelta

    from nora.app.graph_replay import GraphReplay
    from nora.infra.sql.cognitive_graph_schema import PRESENCE_EVENT, REGISTRY
    from tests.infra.test_replay_receipt import receipts
    from tests.infra.test_retrieval_scope import AT, DM, OTHER, OTHER_ROOM, PERSON, UNIT

    await scenario.item("first-room", at=AT - timedelta(seconds=4))
    await scenario.item("sealed-room", room=DM, dm=True, person=OTHER,
                        at=AT - timedelta(seconds=3))
    await scenario.item("second-room", room=OTHER_ROOM, at=AT - timedelta(seconds=2))
    at = AT - timedelta(seconds=1)
    ms = int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="place-change", unit=UNIT, kind="item", table_name=PRESENCE_EVENT.name,
        ))
        await conn.execute(sa.insert(PRESENCE_EVENT).values(
            graph_id="place-change", unit=UNIT, subject_id=PERSON, person_id=PERSON,
            circle_id="fixture-circle", event="stay_began", episode_ts=ms, at_ts=ms,
            source_healthy=True, proof_from_ts=ms - 1000, proof_to_ts=ms,
            occurred_at=at, asserted_at=at, exposure="internal",
        ))
    await bootstrap_ready(scenario.engine)
    plan = await GraphReplay(receipts(scenario), 4).inspect(UNIT, AT)
    batches = [(b.group.room, tuple(s.graph_id for s in b.stimuli)) for b in plan.batches]
    assert batches == [
        (f"signal:{DM}", ("sealed-room",)),
        (None, ("first-room", "second-room", "place-change")),
    ]
    [unit] = [batch for batch in plan.batches if batch.group.room is None]
    assert unit.stimuli[-1].kind == "presence_change"

