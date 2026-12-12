"""Replay uses the shared wake runner with historical read and write bounds."""

import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_STIMULUS, MEDIA_ITEM
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.memory import ActRefused, Refusal, WakeClosed, declare_act, parse_intention_operation
from nora.memory.app.act_scope import active_act_authority
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import Revise
from nora.memory.wire import WAKE_HISTORY_TOOLS
from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL, PASS, PERSON, _rows, _service
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_graph_debrief import opening
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner

HISTORICAL = replace(PASS, occasion="wake_history", clock=datetime(2024, 5, 2, tzinfo=UTC))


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
    assert stays == [[(end, {"kind": "stay", "place_label": "Pier"})], [(None, {"kind": "stay"})]]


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

    floor_names = ("clock", "members", "presence", "transcript", "rooms", "reads", "documents")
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
    presence_tag = re.search(r"<presence\b[^>]*>\s*(<room[^>]*>)", replay_prompt)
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
