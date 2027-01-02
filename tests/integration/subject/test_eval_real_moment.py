"""A past reflection run again: what stood at its start is there, and nothing of afterwards."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from evals.case import Anchor, Stimulus
from evals.outcome import PASS
from evals.runner import Runner
from nora.domain.acquaintances import SAME_PERSON
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import room_handle
from nora.domain.lineage import ACQUAINTANCE, BODY, Lineage, LineageEntry
from nora.domain.ports import Roster
from nora.domain.run_budget import RunBudget
from nora.infra.sql import create_sql_engine
from nora.infra.sql.activity_schema import HEAD as ACTIVITY_HEAD
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_STIMULUS_CLAIM,
    PRESENCE_EVENT,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.graph_revocations import capture_restore_revocations, install_revocations_in
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.presence_events import raise_presence_stimulus
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema import (
    FACE_REFERENCE,
    FACE_WEIGHED,
    MESSAGES,
    METADATA,
    PRESENCE_OCCUPANCY,
    TAG_TRACE,
)
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    PassContext,
    WakeClaim,
    WakeGroup,
    act_pass,
    record_pass_handoff_note,
    settle_pass,
)
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.matters import matters_like
from nora.memory.adapters.wake_claims import _insert_claim
from nora.memory.domain.acts import Act, ActIdentity, Outcome
from nora.memory.domain.admission_ports import NewMatter
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import SubjectSpec, default_policy
from nora.subject.past_reflections import play_reflection
from nora.subject.sandbox import sandbox_database
from nora.subject.trial_time_gate import _TEXT_CLOCKS
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import (
    _AT,
    _AUTHOR,
    _PASS,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
)
from tests.integration.subject.eval_runner_support import (
    JUDGE,
    GeneratedModel,
    case,
    evidence_run,
    rubrics,
)

#: A real start has microseconds; the cut is the last whole millisecond before it.
START = _AT + timedelta(hours=2, microseconds=400)
CUT = _AT + timedelta(hours=2)
LATER = START + timedelta(minutes=5)
#: What the real passes were woken by, and the ways a row comes to be written.
SOURCES = ("message_edit", "message_reaction", "media_item", "platform_observation", "social_item",
           "fetched_pages", "presence_event", "activity_event")
_IDENTITY = (
    f'[persons.{_PERSON}]\nname = "Miles"\n'
    f'[[persons.{_PERSON}.signal]]\nphone = "+852111"\nuuid = "{_AUTHOR}"\n'
)


async def _dated(engine, at: datetime) -> None:
    """What was written just now, as if it had been written at `at`: rows and their history."""
    now = datetime.now(UTC) - timedelta(days=1)
    ms, now_ms = (int(moment.timestamp() * 1000) for moment in (at, now))
    async with engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        await conn.execute(sa.text("""
            UPDATE row_history SET image = (
                SELECT jsonb_object_agg(key, CASE
                       WHEN jsonb_typeof(value) = 'number'
                       THEN CASE WHEN CAST(value AS numeric) BETWEEN :now_ms AND 2 * :now_ms
                                 THEN to_jsonb(CAST(:ms AS bigint)) ELSE value END
                       WHEN value #>> '{}' ~ '^[0-9]{4}-[0-9-]{5}[T ]'
                       THEN CASE WHEN CAST(value #>> '{}' AS timestamptz) > :now
                                 THEN to_jsonb(CAST(:at AS timestamptz)) ELSE value END
                       ELSE value END) FROM jsonb_each(image))
             WHERE recorded_at > :now AND image IS NOT NULL
        """).bindparams(sa.bindparam("now_ms", type_=sa.BigInteger)),
            {"now": now, "at": at, "now_ms": now_ms, "ms": ms})
        for column in (c for table in METADATA.sorted_tables for c in table.c
                       if c.computed is None and not c.primary_key):
            if isinstance(column.type, sa.DateTime):
                await conn.execute(sa.update(column.table).where(column > now).values(
                    {column: at}))
            elif isinstance(column.type, sa.BigInteger):
                await conn.execute(sa.update(column.table).where(
                    column.between(now_ms, 2 * now_ms)).values({column: ms}))
            elif (column.table.name, column.name) in _TEXT_CLOCKS:
                await conn.execute(sa.update(column.table).where(
                    sa.cast(column, sa.DateTime(timezone=True)) > now).values(
                        {column: at.isoformat(" ")}))


async def _message(engine, registration, name: str, at: datetime, recorded: datetime) -> str:
    """One more message of `at`; the graph id its trigger has."""
    before = {s.graph_id for s in await SqlGraphStimuli(engine).read(_UNIT)}
    plain = _Writer(engine, registration)._message()
    await SqlRecordStore(engine, registration=registration).append(
        message=replace(plain, timestamp=int(at.timestamp() * 1000), body=f"Generated {name}."),
        person_id=_PERSON)
    await _dated(engine, recorded)
    [new] = {s.graph_id for s in await SqlGraphStimuli(engine).read(_UNIT)} - before
    return new


async def _everything(engine) -> None:
    """A unit with an item and a trigger of every kind that woke the real reflections."""
    registration = _registration(clock=lambda: _AT)
    for source in SOURCES:
        await _Writer(engine, registration).write(source)
    stimuli, acts = SqlGraphStimuli(engine), SqlActStore(engine, registration)
    context = replace(_PASS, pass_id="pass-with-a-note")  # noqa: S106
    authority = ActAuthority(_UNIT, _PERSON, room=_PASS.room, pass_context=context)
    with act_pass(authority, ActEnvelope(acts)):
        await record_pass_handoff_note("Generated note.")
        await settle_pass()
    failed = Act(ActIdentity("test-executor", _PASS.pass_id, 0), "delivery", "test-destination",
                 replace(authority, pass_context=_PASS), "unknown")
    assert await acts.reserve(failed)
    await acts.observe(failed, Outcome("failed"))
    await SqlCognitiveGraph(engine).create(CLAIM, {
        "id": "over-by-now", "unit": _UNIT, "kind": "claim", "basis": "inferred",
        "reasoning": "induced", "confidence": "low", "part": "fact",
        "content": {"text": "Generated plan."}, "state": "live", "writer": "generated",
        "exposure": "internal", "asserted_at": _AT, "valid_to": _AT + timedelta(minutes=30)})
    async with engine.begin() as conn:  # The writer's source had no watch, so it woke nobody.
        presence = await conn.scalar(sa.update(PRESENCE_EVENT).values(
            source_healthy=True).returning(PRESENCE_EVENT.c.graph_id))
        await raise_presence_stimulus(
            conn, unit=_UNIT, graph_id=presence, at=_AT, subject_id=_PERSON, kind="stay_began",
            emission=registration.emission)
    at = _AT + timedelta(minutes=30)
    await stimuli.append(GraphStimulus(_UNIT, "valid_to", "over-by-now", at, "clock",
                                       occurrence=at.isoformat()))
    await stimuli.append(GraphStimulus(_UNIT, "aggregate_crossing", presence, at,
                                       "presence_stays", occurrence="generated"))
    await _dated(engine, _AT + timedelta(hours=1))


#: What a reflection that looks something up asks for, one after another.
_LOOKS = (("graph_search", {"query": "plan"}),
          ("transcript_read", {"room": room_handle(f"signal:{_ROOM}")}))


class _Reflection(GeneratedModel):
    """Says nothing, as the stub does, or looks something up first."""

    def __init__(self, looks: bool) -> None:
        super().__init__(reply="")
        self.looks = looks

    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        done = sum(m["role"] == "tool" for m in body["messages"])
        if self.looks and done < len(_LOOKS):
            return await self._tool_call(request, body, *_LOOKS[done])
        return await self._text(request, body)


async def _closed(engine, claim: WakeClaim) -> None:
    """The real reflection's own record: taken up at its start, and all of it closed."""
    async with engine.begin() as conn:
        await _insert_claim(conn, claim)
    await _dated(engine, START + timedelta(milliseconds=1))
    c = GRAPH_STIMULUS_CLAIM.c
    async with engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(c.pass_id == claim.pass_id)
                           .values(state="closed", settled=LATER))
    await _dated(engine, LATER)


async def _entity_link_and_habit(engine) -> None:
    graph = SqlCognitiveGraph(engine)
    for name in ("boat", "pier"):
        await graph.create(ENTITY, {
            "id": name, "unit": _UNIT, "kind": "entity", "name": f"Generated {name}",
            "basis": "inferred", "reasoning": "deduced", "confidence": "high",
            "state": "admitted", "writer": "generated", "exposure": "internal",
            "asserted_at": _AT})
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_OCCUPANCY).values(
            subject_id=_PERSON, place_id=1, hour_of_week=1, dwell_ms=1, build_id=1,
            build_lineage={}, updated_ts=int(_AT.timestamp() * 1000)))
    await graph.create(EDGE, {
        "id": "boat-at-pier", "unit": _UNIT, "kind": "edge", "type": "about", "src_id": "boat",
        "dst_id": "pier", "basis": "committed", "state": "live", "writer": "generated",
        "exposure": "internal", "asserted_at": _AT})
    await _dated(engine, _AT)


async def _over_since(engine) -> None:
    """A plan and a link of two people that stood at the start, and that are over today."""
    # Everybody in the room is registered, so it may be told who is in a picture.
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id=_ROOM, observed_at=_AT,
        roster=Roster(True, (frozenset({_AUTHOR}),)))
    graph, until = SqlCognitiveGraph(engine), START + timedelta(days=1)
    claim = {"unit": _UNIT, "kind": "claim", "basis": "inferred", "reasoning": "deduced",
             "confidence": "high", "state": "live", "writer": "generated",
             "exposure": "internal", "asserted_at": _AT, "valid_to": until}
    await graph.create(CLAIM, {
        **claim, "id": "regatta", "part": "situation", "sort": "plan",
        "title": "Generated regatta", "content": {"text": "Generated regatta."}})
    who = Lineage.of({BODY: [LineageEntry(ACQUAINTANCE, "rower")]})
    await graph.create(ENTITY, {
        "id": "rower", "unit": _UNIT, "kind": "entity", "name": "Generated rower",
        "basis": "inferred", "reasoning": "deduced", "confidence": "high", "state": "admitted",
        "writer": "generated", "exposure": "internal", "asserted_at": _AT,
        "lineage": who.to_json()})
    await graph.create(CLAIM, {
        **claim, "id": "rower-is-miles", "part": "fact", "attribute": SAME_PERSON, "value": "yes",
        "content": {"text": "Generated link."}})
    for end in ("rower", pointer_id(_UNIT, "identity", _PERSON)):
        await graph.create(EDGE, {
            "id": f"about-{end}", "unit": _UNIT, "kind": "edge", "type": "about",
            "src_id": "rower-is-miles", "dst_id": end, "basis": "committed", "state": "live",
            "writer": "generated", "exposure": "internal", "asserted_at": _AT})
    await _dated(engine, _AT)


async def _holds_then(driver) -> tuple[tuple[str, ...], list[str]]:
    """The plans held like a new one, and whom the links are about, as the replay tells it."""
    async with driver.engine.connect() as conn:
        plans = await matters_like(conn, _UNIT, None, NewMatter(
            "plan", "Generated regatta", "Generated regatta.", None), zone=HONG_KONG)
    links = await driver.subject.deps.access.acquaintance_links(_UNIT)
    return plans, [link.acquaintance for link in links]


async def _standing(engine) -> tuple[str, datetime, int, dict[str, int]]:
    """Entity's name, link's date, time at a place, and how many rows some tables have."""
    async with engine.connect() as conn:
        return (await conn.scalar(sa.select(ENTITY.c.name).where(ENTITY.c.id == "boat")),
                await conn.scalar(sa.select(EDGE.c.asserted_at).where(
                    EDGE.c.id == "boat-at-pier")),
                await conn.scalar(sa.select(PRESENCE_OCCUPANCY.c.dwell_ms)),
                {table.name: await conn.scalar(sa.select(sa.func.count()).select_from(table))
                 for table in (MESSAGES, *_NOT_RESTORED)})


#: Three that a reflection reads, and one that it finds empty as every restore leaves it.
_NOT_RESTORED = (TAG_TRACE, FACE_WEIGHED, FACE_REFERENCE, ACTIVITY_HEAD)


async def _not_restored(engine, at: datetime) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(TAG_TRACE).values(
            tag_id=f"turn-{at}", conversation_id=_ROOM, unit=_UNIT, messages=[], transcript=[],
            outcome="send_reply", created_at=int(at.timestamp() * 1000)))
        await conn.execute(sa.insert(FACE_WEIGHED).values(
            unit=_UNIT, graph_id=f"picture-{at}", known="nobody", weighed_at=at))
        await conn.execute(sa.insert(FACE_REFERENCE).values(
            id=uuid4(), unit=_UNIT, person_id=_PERSON, vector=[0.0] * 128, matcher="generated",
            picture_sha256="0" * 64, source="generated", source_at=at, quality={},
            confirmed=False, learned=False, created_at=at))
        await conn.execute(sa.insert(ACTIVITY_HEAD).values(
            person_id=_PERSON, source=f"generated-{at}", account_key="", units=[_UNIT],
            observed_at=at, visibility="unit", availability="online", activities=[], sessions=[]))


@pytest.mark.parametrize("looks", [False, True], ids=["silent", "looks something up"])
async def test_a_past_reflection_is_run_again_from_just_before_its_start(
    clean_pg_url, pg_template, tmp_path, monkeypatch, looks,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    # A real prompt is near the limit of what a judge may read, and nobody judges here.
    monkeypatch.setattr("evals.projection.MAX_PROJECTION_BYTES", 1000)
    stood, started, ceilings, held = [], [], [], []

    def context(*args, ceiling, **given):
        ceilings.append(ceiling)
        return PassContext(*args, ceiling=ceiling, **given)

    monkeypatch.setattr("nora.app.wake_pass.PassContext", context)

    async def play(driver, clock, claim):
        stood.append(await _standing(driver.engine))
        left = await play_reflection(driver, clock, claim)
        started.append(clock())
        held.append(await _holds_then(driver))
        return left

    monkeypatch.setattr("evals.window_stimulus.play_reflection", play)
    async with sandbox_database(clean_pg_url, template=pg_template) as saved:
        engine = create_sql_engine(saved)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, await capture_restore_revocations(clean_pg_url))
            await _everything(engine)
            await _entity_link_and_habit(engine)
            await _over_since(engine)
            await _not_restored(engine, _AT)
            registration = _registration(clock=lambda: _AT)
            just_before = START - timedelta(milliseconds=1)
            last = await _message(engine, registration, "message of just before",
                                  just_before, just_before)
            waiting = tuple(sorted(await SqlGraphStimuli(engine).read(_UNIT), key=lambda s: (
                s.eligible_at, s.kind, s.graph_id, s.occurrence)))
            real = WakeClaim(WakeGroup(_UNIT, None), waiting, START, "settled")
            await _closed(engine, real)
            await _message(engine, registration, "message that came late",
                           _AT + timedelta(minutes=50), LATER)
            async with engine.begin() as conn:
                await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "boat").values(
                    name="Generated ferry"))
                await conn.execute(sa.update(EDGE).where(EDGE.c.id == "boat-at-pier").values(
                    asserted_at=_AT + timedelta(minutes=10)))
                await conn.execute(sa.update(PRESENCE_OCCUPANCY).values(
                    dwell_ms=2, updated_ts=int(LATER.timestamp() * 1000)))
            await _not_restored(engine, LATER)
            await _dated(engine, LATER)
            assert await _standing(engine) == (
                "Generated ferry", _AT + timedelta(minutes=10), 2, {
                    "messages": 5, "tag_trace": 2, "face_weighed": 2, "face_reference": 2,
                    "activity_head": 3})
        finally:
            await engine.dispose()
        assert last in {s.graph_id for s in waiting}
        assert {(s.kind, s.source) for s in waiting} >= {
            ("new_item", "messages"), ("new_item", "message_edit"), ("new_item", "media_item"),
            ("new_item", "message_reaction"), ("new_item", "platform_observation"),
            ("new_item", "social_item"), ("new_item", "fetched_pages"),
            ("new_item", "activity_event"), ("presence_change", "presence_event"),
            ("aggregate_crossing", "presence_stays"), ("valid_to", "clock"),
            ("failed_act", "nora_act_outcome"), ("leftovers", "engagement"),
        }
        model = _Reflection(looks)
        moment = replace(case((Stimulus(id="reflection", reflection=real.pass_id),), ()),
                         anchor=Anchor("signal", _ROOM, int(CUT.timestamp() * 1000)))
        runner = Runner(
            revocation_authority_url=clean_pg_url, source_url=clean_pg_url, template_cut=CUT,
            subject=SubjectSpec(
                database_url="", workdir=tmp_path / "unused", identity=_IDENTITY,
                policy=default_policy(("signal", _ROOM), unit=_UNIT).replace(
                    'persons = "*"', f'persons = ["{_PERSON}"]') + "home_room = true\n",
                overrides={"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                           "media.recognition.enabled": True,
                           "media.recognition.group_pictures": True,
                           "dreamer.enabled": True, "dreamer.reasoning_effort": "high",
                           "memory.index.embed": False}),
            model=model, judge_model=JUDGE, rubrics=rubrics(tmp_path), wait_seconds=30,
            budget=RunBudget(max_requests=6, max_output_tokens=400_000),
            saved_database=make_url(saved).database)
        with evidence_run(tmp_path) as evidence:
            trial = await runner.run(moment)
            events = read_events(evidence.path)
    assert trial.error is None, trial.error
    assert trial.verdict == PASS
    [played] = [row for row in events if row["kind"] == "reflection.played"]
    assert (played["pass_id"], played["state"], played["stimuli"]) == (
        real.pass_id, "closed", len(waiting))
    assert played["unanswered"] == [{"trigger": "leftovers", "state": "released"}]
    assert stood == [("Generated boat", _AT, 1, {
        "messages": 4, "tag_trace": 1, "face_weighed": 1, "face_reference": 1,
        "activity_head": 0})] and started == [START]
    assert ceilings == [None]  # Its reads take the way of a live one.
    prompt = json.dumps(model.requests[0]["messages"])
    assert "Generated message of just before." in prompt
    assert "Generated message that came late." not in prompt
    # Each asks what is so at the start, which is long ago: a picture was new, and nothing over.
    assert datetime.now(UTC) - START > timedelta(weeks=3)
    waits = "Nora has not looked for people she knows in it yet"
    assert waits in prompt
    assert held == [(("regatta",), ["rower"])]
    assert len(model.requests) == (1 + len(_LOOKS) if looks else 1)
    if looks:
        assert waits in str(model.requests[-1]["messages"][-1]["content"])
    assert trial.usage["requests"] == len(model.requests)
