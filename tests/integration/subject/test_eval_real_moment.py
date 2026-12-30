"""One real moment played to its end: every kind of trigger is there once, and all of it is told."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from evals.case import Anchor, Stimulus, Window
from evals.outcome import PASS
from evals.runner import Runner
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.run_budget import RunBudget
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_STIMULUS, PRESENCE_EVENT
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import capture_restore_revocations, install_revocations_in
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.presence_events import raise_presence_stimulus
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    WakeClaim,
    WakeGroup,
    act_pass,
    record_pass_handoff_note,
    settle_pass,
)
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.domain.acts import Act, ActIdentity, Outcome
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import SubjectSpec, default_policy
from nora.subject.sandbox import sandbox_database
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

UNTIL = _AT + timedelta(hours=2)
CUT = UNTIL - timedelta(milliseconds=1)
#: What the real passes were woken by, and the ways a row comes to be written.
SOURCES = ("message_edit", "message_reaction", "media_item", "platform_observation", "social_item",
           "fetched_pages", "presence_event", "activity_event")
_IDENTITY = (
    f'[persons.{_PERSON}]\nname = "Miles"\n'
    f'[[persons.{_PERSON}.signal]]\nphone = "+852111"\nuuid = "{_AUTHOR}"\n'
)


async def _dated(engine, at: datetime) -> None:
    """What was written just now, as if it had been recorded at `at`."""
    now = datetime.now(UTC) - timedelta(days=1)
    async with engine.begin() as conn:
        for column in (ROW_HISTORY.c.recorded_at, ROW_HISTORY.c.superseded_at,
                       GRAPH_STIMULUS.c.recorded_at):
            await conn.execute(sa.update(column.table).where(column > now).values({column: at}))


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


class _Reflection(GeneratedModel):
    """Says nothing, as the stub does, or looks something up first."""

    def __init__(self, looks: bool) -> None:
        super().__init__(reply="")
        self.looks = looks

    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        if self.looks and not any(m["role"] == "tool" for m in body["messages"]):
            return await self._tool_call(request, body, "graph_search", {"query": "plan"})
        return await self._text(request, body)


@pytest.mark.parametrize("looks", [False, True], ids=["silent", "looks something up"])
async def test_a_real_moment_is_played_to_its_end(
    clean_pg_url, pg_template, tmp_path, monkeypatch, looks,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    # A real prompt is near the limit of what a judge may read, and nobody judges here.
    monkeypatch.setattr("evals.projection.MAX_PROJECTION_BYTES", 1000)
    async with sandbox_database(clean_pg_url, template=pg_template) as saved:
        engine = create_sql_engine(saved)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, await capture_restore_revocations(clean_pg_url))
            await _everything(engine)
            registration = _registration(clock=lambda: _AT)
            between = await _message(engine, registration, "message of the last minute",
                                     UNTIL - timedelta(seconds=30), UNTIL - timedelta(seconds=29))
            last = await _message(engine, registration, "message after the cut", UNTIL, UNTIL)
            after = await _message(engine, registration, "message of afterwards",
                                   UNTIL + timedelta(seconds=5), UNTIL + timedelta(seconds=5))
            waiting = [s for s in await SqlGraphStimuli(engine).read(_UNIT) if s.graph_id != after]
        finally:
            await engine.dispose()
        assert {s.graph_id for s in waiting} >= {between, last}
        assert {(s.kind, s.source) for s in waiting} >= {
            ("new_item", "messages"), ("new_item", "message_edit"), ("new_item", "media_item"),
            ("new_item", "message_reaction"), ("new_item", "platform_observation"),
            ("new_item", "social_item"), ("new_item", "fetched_pages"),
            ("new_item", "activity_event"), ("presence_change", "presence_event"),
            ("aggregate_crossing", "presence_stays"), ("valid_to", "clock"),
            ("failed_act", "nora_act_outcome"), ("leftovers", "engagement"),
        }
        model = _Reflection(looks)
        ms = lambda at: int(at.timestamp() * 1000)  # noqa: E731
        moment = replace(case((Stimulus(id="reflection", window=Window(
            since_ms=ms(UNTIL) - 60_000, until_ms=ms(UNTIL), recorded_deliveries=())),), ()),
            anchor=Anchor("signal", _ROOM, ms(CUT)))
        runner = Runner(
            revocation_authority_url=clean_pg_url, source_url=clean_pg_url, template_cut=CUT,
            subject=SubjectSpec(
                database_url="", workdir=tmp_path / "unused", identity=_IDENTITY,
                policy=default_policy(("signal", _ROOM), unit=_UNIT).replace(
                    'persons = "*"', f'persons = ["{_PERSON}"]') + "home_room = true\n",
                overrides={"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                           "dreamer.enabled": True, "dreamer.reasoning_effort": "high",
                           "memory.index.embed": False,
                           "cognition.tick_seconds": 60}),
            model=model, judge_model=JUDGE, rubrics=rubrics(tmp_path), wait_seconds=30,
            budget=RunBudget(max_requests=6, max_output_tokens=400_000),
            saved_database=make_url(saved).database)
        with evidence_run(tmp_path) as evidence:
            trial = await runner.run(moment)
            events = read_events(evidence.path)
    assert (trial.verdict, trial.error) == (PASS, None)
    [wake] = [row for row in events if row["kind"] == "window.wake"]
    expected = WakeClaim(WakeGroup(_UNIT, None), tuple(waiting), UNTIL, "settled")
    assert (wake["state"], wake["item_count"]) == ("closed", len(waiting))
    assert wake["pass_id"] == expected.pass_id
    [back] = [row for row in events if row["kind"] == "window.given_back"]
    assert (back["trigger"], back["state"], back["pass_id"]) == (
        "leftovers", "released", wake["pass_id"])
    [marked] = [row for row in events if row["kind"] == "window.marked"]
    assert {k: n for k, n in marked["counts"].items() if n} == {"messages": 1}
    prompt = json.dumps(model.requests[0]["messages"])
    assert prompt.count("Generated message of the last minute.") == 1
    assert prompt.count("Generated message after the cut.") == 1
    assert "Generated message of afterwards." not in prompt
    assert len(model.requests) == (2 if looks else 1)
    assert trial.usage["requests"] == len(model.requests)
