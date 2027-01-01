"""Nora looks at a room of an invented story that went quiet, at the story's own time."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from evals.checkpoint import checkpoint_database
from evals.outcome import ERROR, PASS
from evals.runner_cli import _offline_reflection_stub
from nora.app.bridge_queue import WorkRunner
from nora.app.quiet_look import QuietLooks
from nora.domain.engagement import QUIET_LOOK
from nora.infra.sql.bridge_store import WORK_UNFINISHED
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, NORA_PASS_OUTPUT
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK, TAG_TRACE
from nora.subject.story import ZONE
from nora.subject.story_quiet import QuietRooms
from tests.integration.subject.eval_runner_support import GeneratedModel, evidence_run
from tests.integration.subject.test_story_play import _cases, _runner, _shown
from tests.integration.subject.test_story_play import _credentials as _credentials
from tests.integration.subject.test_story_play import empty as empty


@pytest.fixture(autouse=True)
def _zone(monkeypatch):
    """The story's own zone, wherever the test runs: Nora reads the process's."""
    with monkeypatch.context() as patched:
        patched.setenv("TZ", ZONE)
        time.tzset()
        yield
    time.tzset()


@pytest.mark.parametrize("on", [True, False], ids=["switch on", "switch off"])
async def test_a_quiet_room_of_a_story_is_looked_at_when_the_story_says_so(
    empty, clean_pg_url, tmp_path, example_config_path, on,
):
    """Two people talk until 10:00:20; a picture at 11:40 is followed by words within the minute."""
    story, (lived, _) = _cases(tmp_path)
    looks = []

    async def model(request):
        asked = await request.json()
        if "Nobody has called you" in _shown(asked):
            looks.append(asked)
        return await _offline_reflection_stub(request)

    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path,
                     **{"engagement.queue.look_when_quiet": on})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == PASS, trial.error
    engine = create_sql_engine(str(sa.make_url(clean_pg_url).set(
        database=checkpoint_database(lived.stimuli[-1].checkpoint),
    ).render_as_string(hide_password=False)))
    try:
        async with engine.connect() as conn:
            work, trace = BRIDGE_WORK.c, TAG_TRACE.c
            rows = (await conn.execute(sa.select(work.payload, work.state, work.result).where(
                work.kind == QUIET_LOOK).order_by(work.id))).all()
            began = list(await conn.scalars(sa.select(trace.started_at).where(
                trace.occasion == QUIET_LOOK)))
    finally:
        await engine.dispose()
    if not on:
        assert (looks, rows, began) == ([], [], [])
        return
    assert looks and "lunch at the pier?" in _shown(looks[0])
    ran = [row for row in rows if row.result["disposition"] == "silent"]
    assert [row.payload["message"]["body"] for row in ran] == ["yes, one o'clock"]
    assert len(rows) == 3 and {row.state for row in rows} == {"done", "intentional_skip"}
    assert len(began) == 1
    clocks = _shown(looks[0]).partition("<clock>")[2][:200]
    assert "10:02" in clocks


async def test_a_slow_queue_makes_no_look_late_and_loses_none(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    """Nobody goes about, so nothing but the talk itself stops the story between two messages."""
    claim_next = WorkRunner._claim_next

    async def slowly(self, *args, **known):
        await asyncio.sleep(1)
        return await claim_next(self, *args, **known)

    ask, waits = QuietRooms.next, []

    async def asked(self, before):
        look = await ask(self, before)
        async with self._engine.connect() as conn:
            waits.extend(await conn.scalars(sa.select(
                BRIDGE_WORK.c.due_at > sa.func.now() + sa.text("interval '1 year'")).where(
                    BRIDGE_WORK.c.kind == QUIET_LOOK,
                    BRIDGE_WORK.c.state == "pending")))
        return look

    monkeypatch.setattr(WorkRunner, "_claim_next", slowly)
    monkeypatch.setattr(QuietRooms, "next", asked)
    story, (lived, _) = _cases(tmp_path, events=_talk)
    runner = _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                     example_config_path, **{"engagement.queue.look_when_quiet": True})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == PASS, trial.error
    engine = create_sql_engine(str(sa.make_url(clean_pg_url).set(
        database=checkpoint_database(lived.stimuli[-1].checkpoint),
    ).render_as_string(hide_password=False)))
    try:
        async with engine.connect() as conn:
            began = list(await conn.scalars(sa.select(TAG_TRACE.c.started_at).where(
                TAG_TRACE.c.occasion == QUIET_LOOK).order_by(TAG_TRACE.c.started_at)))
    finally:
        await engine.dispose()
    # Two minutes after 10:00:20, and after 11:46:00, the last words of the part.
    due = [datetime.fromisoformat(f"2026-11-20T{at}+08:00") for at in ("10:02:20", "11:48:00")]
    late = [at / 1000 - when.timestamp() for at, when in zip(began, due, strict=True)]
    assert all(0 <= seconds < 30 for seconds in late), late
    assert waits and all(waits), "a look waits for the story's time, however long she takes"


def _talk(events):
    last = {**events["m1"], "id": "m6", "text": "here now", "at": "2026-11-20T11:46:00+08:00"}
    told = [*events.values(), last]
    return sorted((event for event in told if event["type"] not in ("stay", "way")),
                  key=lambda event: event["at"])


@pytest.mark.parametrize("fault", ["not taken", "taken and not ended"])
async def test_a_part_that_ends_before_its_looks_have_is_an_error(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch, fault,
):
    async def nothing(self, *_):
        return None

    async def only_marks(self, look):
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == look.work).values(state="running"))

    if fault == "not taken":
        monkeypatch.setattr(QuietRooms, "next", nothing)
    else:
        monkeypatch.setattr(QuietRooms, "take", only_marks)
        monkeypatch.setattr(QuietRooms, "ended", nothing)
    story, (lived, _) = _cases(tmp_path)
    runner = _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                     example_config_path, **{"engagement.queue.look_when_quiet": True})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == ERROR and "looks at quiet rooms were never ended" in str(trial.error)


@pytest.mark.parametrize("ends", [None, "2026-11-20T11:47:00+08:00"], ids=["its part", "the next"])
async def test_a_look_that_the_real_clock_opened_is_an_error(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch, ends,
):
    """The real two minutes pass while the story stands still, before its player has the look. The
    one look is due at 11:48, in the part that is played or in the next."""
    owed, ask = QuietLooks.owed, QuietRooms.next

    def over(self, *args):
        return datetime.now(UTC) if owed(self, *args) is not None else None

    async def late(self, before):
        # All that is said is admitted and each look it owes has run, however slow the queue is.
        await self._none_left(
            BRIDGE_WORK.c.kind.in_(("ingest", QUIET_LOOK)),
            BRIDGE_WORK.c.state.in_(WORK_UNFINISHED))
        return await ask(self, before)

    monkeypatch.setattr(QuietLooks, "owed", over)
    monkeypatch.setattr(QuietRooms, "next", late)
    story, (lived, _) = _cases(
        tmp_path, live_until=ends, events=lambda told: [
            event for event in _talk(told) if event["id"] in ("d1", "m6")])
    runner = _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                     example_config_path, **{"engagement.queue.look_when_quiet": True})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == ERROR and "taken before their time" in str(trial.error)


async def test_what_a_look_wrote_and_did_not_send_is_told_to_the_next_as_why_it_was_silent(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    """Every turn of this model ends in the loose words «Nothing to write.». The private message is
    a call, whose loose words are delivered; the two looks are not."""
    shown = []

    async def model(request):
        shown.append(_shown(await request.json()))
        return await _offline_reflection_stub(request)

    story, (lived, _) = _cases(tmp_path, events=_talk)
    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path,
                     **{"engagement.queue.look_when_quiet": True})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == PASS, trial.error
    engine = create_sql_engine(str(sa.make_url(clean_pg_url).set(
        database=checkpoint_database(lived.stimuli[-1].checkpoint),
    ).render_as_string(hide_password=False)))
    out = NORA_PASS_OUTPUT.c
    try:
        async with engine.connect() as conn:
            kept = [(row.occasion, row.output_kind, row.content, row.silence_reason)
                    for row in await conn.execute(sa.select(
                        out.occasion, out.output_kind, out.content, out.silence_reason).where(
                            out.output_kind.in_(("expression", "silence"))))]
    finally:
        await engine.dispose()
    uncalled = [row[1:] for row in kept if row[0] == "proactive"]
    assert uncalled and set(map(str, uncalled)) == {
        str(("silence", None, "“Nothing to write.”"))}
    called = [row[1:] for row in kept if row[0] == "called"]
    assert called and all(row == ("expression", ["Nothing to write."], None) for row in called)
    [later] = [text for text in shown if "Nobody has called you" in text and "here now" in text]
    assert "Silent because “Nothing to write.” At 2026-11-20T10:02" in later
    assert "Decision expression. Nothing to write. At 2026-11-20T10:02" not in later


async def test_a_look_that_leaves_a_private_note_alone_has_ended(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    """Through the real loop: the call ends the turn, and no words of code's own are its reason."""
    note = "They are fine without me."
    asked = []

    async def model(request):
        body = await request.json()
        if "Nobody has called you" in _shown(body):
            asked.append(body)
            leaves = GeneratedModel(first_tool=("message_send", {"handoff_note": note}))
            return await leaves(request)
        return await _offline_reflection_stub(request)

    story, (lived, _) = _cases(tmp_path, events=_talk)
    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path,
                     **{"engagement.queue.look_when_quiet": True})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == PASS, trial.error
    engine = create_sql_engine(str(sa.make_url(clean_pg_url).set(
        database=checkpoint_database(lived.stimuli[-1].checkpoint),
    ).render_as_string(hide_password=False)))
    out = NORA_PASS_OUTPUT.c
    try:
        async with engine.connect() as conn:
            kept = {(row.output_kind, (row.content or {}).get("text"), row.silence_reason)
                    for row in await conn.execute(sa.select(
                        out.output_kind, out.content, out.silence_reason).where(
                            out.occasion == "proactive",
                            out.output_kind.in_(("handoff_note", "expression", "silence"))))}
            ended = set(await conn.scalars(sa.select(GRAPH_DEED.c.outcome).where(
                GRAPH_DEED.c.occasion == "proactive")))
    finally:
        await engine.dispose()
    assert len(asked) == 2, "one call to the model for each look"
    assert kept == {("handoff_note", note, None), ("silence", None, None)}
    assert ended == {"silent"}, "a note that nobody got is no answer"
