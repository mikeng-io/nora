"""Run the scheduled judge through its real tools and scoped Postgres reads."""

import asyncio
import json
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.dreamer import AdaptorBudget
from nora.agent.factory import RetryPolicy
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.app.cognition_agent_runner import DreamerAgentRunner
from nora.app.composition_review import build_review_runner
from nora.app.review_pass import REVIEW_RETRY_MAX_SECONDS, REVIEW_RETRY_SECONDS, ReviewPass
from nora.app.startup import StartupError
from nora.app.wake_floor import WakeRoomFloor
from nora.config import ModelRoute
from nora.domain.graph_registration import aggregate_graph_id
from nora.domain.lineage import ROW, Lineage, unresolved
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ReviewInput, WakeInput, wire
from nora.memory.adapters.pass_assembly import PassAssembler
from nora.memory.app.admission import AdmissionService
from nora.memory.domain.pass_declarations import declaration
from nora.obs.metrics import Metrics
from nora.testing.scripted_agent import ScriptedTurn
from tests.fakes import dreamer_runtime_for
from tests.fixtures.dreamer_calls import _tool_results
from tests.infra.test_graph_propose import BASIS
from tests.infra.test_intention_verdict import _tick, _verdicts
from tests.infra.test_lesson_tally import ended, resting, tally_rows
from tests.infra.test_pass_anchors import NOW, SCOPE, reader
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_review_admission import (
    SKILL,
    START,
    changed_tally,
    grade_rows,
    guess,
    health_sample,
    lesson,
    proposal,
    submit,
)
from tests.infra.test_room_busy import service, slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_runner import WakeModel


class _TruncatedReview(WakeModel):
    async def stream(self, *args, **kwargs):
        async for event in super().stream(*args, **kwargs):
            if event.get("messageStop", {}).get("stopReason") == "end_turn":
                event = {"messageStop": {"stopReason": "stop_sequence"}}
            yield event


class _AllCallsInOneTurn(WakeModel):
    async def stream(self, *args, **kwargs):
        calls = max(1, len(self._script) - 1 - self.turn)
        turns = [[event async for event in super(_AllCallsInOneTurn, self).stream(*args, **kwargs)]
                 for _ in range(calls)]
        blocks = [event for turn in turns for event in turn[1:-2]]
        for event in [turns[0][0], *blocks, *turns[0][-2:]]:
            yield event


def _review(scenario, model, *, turns=4):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    metrics = Metrics()

    def room_for(platform, id_):
        return Room(platform=platform, conversation_id=id_, roster_source=None, access=access)

    admission = service(scenario, slots(scenario))
    surface = wire.WakeToolSurface(
        admission, wire.graph_read_tools(scenario.engine, access, lineage, None, None),
        room_for, metrics, content_checks=False, offered=wire.REVIEW_TOOLS,
        allowed_operations=("create_claim",), allowed_parts=wire.REVIEW_PARTS,
    )
    runtime = dreamer_runtime_for(
        models=model, metrics=metrics,
        retry=RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0),
    )
    current = NOW
    rooms = WakeRoomFloor(
        scenario.policy, access, room_for, SqlTranscriptHistory(scenario.engine),
        SqlRecordStore(scenario.engine), PresenceReader(policy=scenario.policy, adapters={}),
        None, lambda _text: None, display_name="Nora", record_chars=4000, prompt_window=20,
    )
    review = ReviewPass(
        targets=wire.SqlReviewTargets(scenario.engine), rooms=rooms,
        assembler=wire.pass_assembler(scenario.engine, access, lineage, None, None),
        surface=surface, admission=admission, agent=DreamerAgentRunner(
            runtime=runtime, metrics=metrics, agent_name="review", bound_tool_arguments=True,
        ),
        instructions=DreamerInstructions(Path("nora/prompts/reflection"), metrics=metrics),
        budget=AdaptorBudget(turns, 5000, 1000, 30.0), model="scripted-judge",
        revisions=dict, policy=scenario.policy, clock=lambda: current,
    )

    async def tick(now=NOW):
        nonlocal current
        current = now
        review.poll(now)
        await review.drain()

    def pass_time(by):
        nonlocal current
        current += by

    tick.next_admission, tick.pass_time = review.next_admission, pass_time
    return tick


def _grade(target, outcome, citation, *, op="create_claim"):
    operation = {"op": op, "part": "grade", "target": target, "grade": outcome,
                 "content": "Generated assessment", "citations": [citation], **BASIS}
    return "graph_propose", {"operations": [operation]}


def _model(target, outcome, citation, *, model=WakeModel):
    return model([ScriptedTurn(tool_calls=[_grade(target, outcome, citation)])])


def _runs(*calls) -> WakeModel:
    """A judge that makes one call in each run, then ends it."""
    model = WakeModel([])
    model._script = [step for name, _ in calls for step in (name, None)]
    model._inputs = [step for _, arguments in calls for step in (json.dumps(arguments), "")]
    return model


def _shown(model) -> list[list[str]]:
    """The rows each run was asked to grade."""
    prompts = [messages[0]["content"][0]["text"] for messages in model.seen if len(messages) == 1]
    return [re.findall(r'role="claim_to_review"[^>]*>\s*\[([\w-]+)\]', text) for text in prompts]


def _proposed(model) -> list[dict]:
    """What each `graph_propose` call told the judge about its one operation."""
    answers = [json.loads(block["text"]) for result in _tool_results(model)
               for block in result["content"] if '"operations"' in block.get("text", "")]
    return [operation for answer in answers for operation in answer["operations"]]


async def _bind_review_subject(scenario, *guesses: str, person=PERSON) -> None:
    key = "review-evidence-subject"
    await scenario.entity(key, pointer_kind="identity", pointer_ref=person)
    for guess_id in guesses:
        await write_edge(scenario, guess_id, key, "about")


async def test_review_grades_due_guess_once_and_removes_it_from_anchors(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    model = _model("guess", "refuted", "later")
    review = _review(scenario, model)
    await review()
    [stored] = await grade_rows(scenario)
    assert tuple(stored)[1:] == ("refuted", "scripted-judge")
    assert model.tools == {"graph_propose", "graph_read", "graph_search"}
    assert "Generated prediction" in model.prompt() and "later" in model.prompt()
    anchors = await reader(scenario).build(declaration("review"), ReviewInput(), SCOPE, NOW)
    assert anchors.cause is None and anchors.review_due == ()
    turns = model.turn
    await review(NOW + timedelta(hours=1))
    assert model.turn == turns


async def test_incomplete_judge_writes_nothing_and_retries_on_its_bound(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    model = _model("guess", "refuted", "later", model=_TruncatedReview)
    review = _review(scenario, model)
    await review()
    assert model.turn == 2
    assert "Proposals staged" in str(_tool_results(model))
    assert await grade_rows(scenario) == []
    await review(NOW + timedelta(seconds=1))
    assert model.turn == 2
    anchors = await reader(scenario).build(declaration("review"), ReviewInput(), SCOPE, NOW)
    assert anchors.review_due == ("guess",)


async def test_a_judge_that_runs_out_of_turns_keeps_the_grade_it_finished(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    model = WakeModel([ScriptedTurn(tool_calls=[
        _grade("guess", "refuted", "later"), *[("graph_read", {"id": "guess"})] * 2,
    ])])
    await _review(scenario, model, turns=2)()
    assert model.turn == 2
    assert [row.grade for row in await grade_rows(scenario)] == ["refuted"]


@pytest.mark.parametrize("turns", [2, 8], ids=["at-the-turn-limit", "at-a-normal-end"])
@pytest.mark.parametrize(("second", "kept"), [
    (_grade("guess", "expired", "later"), []),
    (_grade("guess", "confirmed", "later", op="grade"), []),
    (_grade("other", "confirmed", "later"), ["refuted"]),
], ids=["refused", "unreadable", "for-another-row"])
async def test_a_judge_that_changed_its_mind_leaves_no_old_grade_behind(
    scenario, second, kept, turns,
):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    model = WakeModel([ScriptedTurn(tool_calls=[_grade("guess", "refuted", "later"), second])])
    await _review(scenario, model, turns=turns)()

    assert [answer["status"] for answer in _proposed(model)] == (
        ["ok"] if turns == 2 else ["ok", "refused"])
    assert model.turn == min(turns, 3)
    assert [row.grade for row in await grade_rows(scenario)] == kept


_NONE_KEPT = "No earlier grade for this claim is kept. Send the grade again to have one stored."


@pytest.mark.parametrize("together", [True, False], ids=["one-call", "two-calls"])
@pytest.mark.parametrize("second", [
    _grade("guess", "expired", "later"), _grade("guess", "confirmed", "later", op="grade"),
], ids=["refused", "unreadable"])
async def test_the_judge_is_told_when_its_earlier_grade_is_dropped(scenario, second, together):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    first, again = _grade("guess", "refuted", "later"), _grade("guess", "confirmed", "later")
    name, (one, two) = first[0], (call[1]["operations"] for call in (first, second))
    calls = [(name, {"operations": [*one, *two]})] if together else [first, second]
    model = WakeModel([ScriptedTurn(tool_calls=[*calls, again])])
    await _review(scenario, model, turns=8)()

    earlier, refusal, last = _proposed(model)
    kept = {"status": "ok", "note": "Kept for admission when the review ends."}
    assert refusal["status"] == "refused" and refusal["note"].endswith(_NONE_KEPT)
    if together:
        assert earlier["status"] == "refused" and earlier["note"].endswith(_NONE_KEPT)
    else:
        assert earlier == kept
    assert last == kept
    assert [row.grade for row in await grade_rows(scenario)] == ["confirmed"]


async def test_two_calls_in_one_turn_are_staged_one_after_the_other(scenario, monkeypatch):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    check, order = AdmissionService.check_grade, []

    async def slow_when_good(self, grade, *args):
        order.append(grade.grade)
        problem = await check(self, grade, *args)
        if grade.grade == "refuted":
            await asyncio.sleep(0.2)
        return problem

    monkeypatch.setattr(AdmissionService, "check_grade", slow_when_good)
    model = _AllCallsInOneTurn([ScriptedTurn(tool_calls=[
        _grade("guess", "refuted", "later"), _grade("guess", "expired", "later"),
    ])])
    await _review(scenario, model)()

    assert order == ["refuted", "expired"]
    good, refusal = _proposed(model)
    assert good["note"] == "Kept for admission when the review ends."
    assert refusal["status"] == "refused" and refusal["note"].endswith(_NONE_KEPT)
    assert not await grade_rows(scenario)


async def test_the_judge_is_told_of_the_grade_its_call_ends_with(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    operations = [operation for grade, op in (
        ("refuted", "create_claim"), ("refuted", "grade"), ("confirmed", "create_claim"),
    ) for operation in _grade("guess", grade, "later", op=op)[1]["operations"]]
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": operations})])])
    await _review(scenario, model)()

    replaced, refusal, last = _proposed(model)
    assert replaced == {"status": "ok", "note": "Replaced by the later grade in this call."}
    assert refusal["status"] == "refused" and _NONE_KEPT not in refusal["note"]
    assert last["note"] == "Kept for admission when the review ends."
    assert [row.grade for row in await grade_rows(scenario)] == ["confirmed"]


async def test_the_pause_after_a_run_that_saved_nothing_counts_from_its_end(scenario):
    for row in ("first", "second"):
        await scenario.claim(row, part="guess", prediction="Generated", window_end=AT)
    long_run = timedelta(seconds=2 * REVIEW_RETRY_SECONDS)
    model = WakeModel([], observe=lambda: review.pass_time(long_run))
    review = _review(scenario, model)
    await review(NOW)
    ended = NOW + long_run
    opens = ended + timedelta(seconds=REVIEW_RETRY_SECONDS)
    assert await review.next_admission(UNIT, ended, opens) == (opens, "review_retry")
    await review(opens - timedelta(seconds=1))
    assert _shown(model) == [["first"]]
    await review(opens)
    assert _shown(model) == [["first"], ["second"]]


async def test_a_row_left_ungraded_waits_from_the_end_of_each_long_run(scenario):
    await guess(scenario)
    model = WakeModel([], observe=lambda: review.pass_time(long_run))
    long_run, tick = timedelta(minutes=10), NOW
    review = _review(scenario, model)
    for wait in (5, 10, 20):
        await review(tick)
        ended = tick + long_run
        tick = ended + timedelta(minutes=wait)
        assert await review.next_admission(UNIT, ended, tick) == (tick, "review_retry")


@pytest.mark.parametrize("kinds", ["guesses", "one_of_each"])
async def test_three_due_rows_are_graded_in_three_runs_without_the_retry_pause(scenario, kinds):
    if kinds == "guesses":
        rows = ("first", "second", "third")
        for row in rows:
            await scenario.claim(row, part="guess", prediction="Generated prediction",
                                 window_end=AT, asserted_at=START)
        await _bind_review_subject(scenario, *rows)
        await scenario.item("later")
        calls = [_grade(row, "refuted", "later") for row in rows]
    else:
        rows = ("lesson", "skill", "guess")
        await guess(scenario)
        await _bind_review_subject(scenario, "guess")
        await scenario.item("later")
        await scenario.claim("skill", part="skill", asserted_at=START, content=SKILL)
        await ended(scenario, "skill-leak", "leaked", lesson="skill")
        await lesson(scenario)
        tallies = await tally_rows(scenario)
        calls = [_grade(row, "weakened", tallies[row]["graph_id"]) for row in rows[:2]]
        calls.append(_grade("guess", "refuted", "later"))
    model = _runs(*calls)
    review = _review(scenario, model)
    now = await scenario.now()
    for run in range(3):
        tick = now + timedelta(seconds=run)
        assert await review.next_admission(UNIT, tick, tick) == (tick, "review_due")
        await review(tick)
        assert _shown(model) == [[row] for row in rows[:run + 1]]
        assert len(await grade_rows(scenario)) == run + 1
    end = now + timedelta(days=1)
    assert await review.next_admission(UNIT, now + timedelta(seconds=3), end) is None


@pytest.mark.parametrize("failure", ["unavailable", "nothing_due"])
async def test_a_row_whose_docket_cannot_be_built_keeps_no_other_row_waiting(
    scenario, monkeypatch, failure,
):
    for row in ("broken", "readable"):
        await scenario.claim(row, part="guess", prediction="Generated prediction",
                             window_end=AT, asserted_at=START)
    await _bind_review_subject(scenario, "broken", "readable")
    await scenario.item("later")
    model = _runs(_grade("readable", "refuted", "later"))
    review = _review(scenario, model)
    assemble = PassAssembler.assemble

    async def broken(self, *args, **kwargs):
        built = await assemble(self, *args, **kwargs)
        if built.review_next.target[1] != "broken":
            return built
        return (replace(built, status="unavailable") if failure == "unavailable"
                else replace(built, review_due=()))

    monkeypatch.setattr(PassAssembler, "assemble", broken)
    await review(NOW)
    assert model.turn == 0
    await review(NOW + timedelta(seconds=1))
    assert _shown(model) == [["readable"]]
    assert [row.grade for row in await grade_rows(scenario)] == ["refuted"]
    retry = NOW + timedelta(seconds=REVIEW_RETRY_SECONDS)
    assert await review.next_admission(UNIT, NOW + timedelta(seconds=2), retry) == (
        retry, "review_retry")


async def test_a_refused_grade_is_repaired_from_the_items_behind_the_claim(scenario):
    await guess(scenario)
    await scenario.item("seen", at=AT - timedelta(minutes=5), person=OTHER)
    await scenario.inferred_claim("noted", "seen")
    model = WakeModel([ScriptedTurn(tool_calls=[
        ("graph_search", {"exact_terms": ["noted"], "kind": "claim"}),
        _grade("guess", "refuted", "noted", op="grade"),
        _grade("guess", "refuted", "noted"),
        ("graph_read", {"id": "noted"}),
        _grade("guess", "refuted", "seen"),
    ])])
    await _review(scenario, model, turns=8)()

    assert [row.grade for row in await grade_rows(scenario)] == ["refuted"]
    wrong_op, claim_cited, item_cited = _proposed(model)
    assert (wrong_op["status"], wrong_op["field"]) == ("refused", "op")
    assert "create_claim" in wrong_op["note"]
    assert (claim_cited["status"], claim_cited.get("reason")) == ("refused", "unrooted_citation")
    assert "noted" in claim_cited["note"] and "graph_read" in claim_cited["note"]
    assert item_cited["status"] == "ok"


@pytest.mark.parametrize(("health", "graded"), [("up", ["expired"]), ("down", [])])
async def test_expired_is_saved_from_a_later_exchange_only_when_its_source_was_healthy(
    scenario, health, graded,
):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    await health_sample(scenario, health)
    await scenario.exchange("afterwards", at=AT + timedelta(seconds=30), person=OTHER)
    model = WakeModel([ScriptedTurn(tool_calls=[
        _grade("guess", "expired", "later"),
        ("graph_search", {"kind": "exchange", "since": AT.isoformat()}),
        _grade("guess", "expired", "afterwards"),
    ])])
    await _review(scenario, model, turns=8)()

    assert [row.grade for row in await grade_rows(scenario)] == graded
    too_early, computed = _proposed(model)
    assert too_early["reason"] == "no_later_evidence" and "exchange" in too_early["note"]
    assert "afterwards" not in model.prompt()
    assert computed["status"] == ("ok" if graded else "refused")


async def test_a_staged_grade_admission_refuses_is_logged_with_its_reason(scenario, caplog):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")

    class GradedMeanwhile(WakeModel):
        async def stream(self, *args, **kwargs):
            if self.turn == 1:
                await submit(scenario, proposal("refuted", "guess", ("later",), id_="other"))
            async for event in super().stream(*args, **kwargs):
                yield event

    model = _model("guess", "refuted", "later", model=GradedMeanwhile)
    await _review(scenario, model)()

    assert _proposed(model)[0]["status"] == "ok"
    assert [row.id for row in await grade_rows(scenario)] == ["other"]
    [record] = [r for r in caplog.records if r.name == "nora.app.review_pass"]
    assert "already_graded" in record.getMessage()


async def test_rows_left_ungraded_back_off_without_holding_up_new_ones(scenario):
    await guess(scenario)
    model = WakeModel([])
    review = _review(scenario, model)
    tick, attempts = NOW, 0
    for wait in (5, 10, 20, 40):
        await review(tick)
        attempts += 1
        assert model.turn == attempts
        due = tick + timedelta(minutes=wait)
        assert await review.next_admission(UNIT, tick, due) == (due, "review_retry")
        await review(due - timedelta(seconds=1))
        assert model.turn == attempts, f"retried before {wait} minutes"
        tick = due

    await scenario.claim("fresh", part="guess", prediction="Fresh prediction", window_end=AT)
    held = tick - timedelta(seconds=1)
    await review(held)
    latest = model.seen[-1][0]["content"][0]["text"]
    assert model.turn == attempts + 1
    assert "Fresh prediction" in latest and "Generated prediction" not in latest

    for _ in range(12):
        tick, _rule = await review.next_admission(UNIT, held, held + timedelta(days=3))
        assert tick - held <= timedelta(seconds=REVIEW_RETRY_MAX_SECONDS)
        await review(tick)
        held = tick
    assert await grade_rows(scenario) == []


@pytest.mark.parametrize("failure", ["unavailable", "nothing_due", "raises"])
async def test_rows_whose_docket_cannot_be_built_wait_and_are_reviewed_later(
    scenario, monkeypatch, failure,
):
    await guess(scenario)
    model = WakeModel([])
    review = _review(scenario, model)
    assemble, reads = PassAssembler.assemble, []

    async def broken(self, *args, **kwargs):
        reads.append(args[0])
        if failure == "raises":
            raise OSError("generated failure")
        built = await assemble(self, *args, **kwargs)
        return (replace(built, status="unavailable") if failure == "unavailable"
                else replace(built, review_due=()))

    with monkeypatch.context() as patch:
        patch.setattr(PassAssembler, "assemble", broken)
        for _ in range(2):
            await review(NOW)
        assert (reads, model.turn) == (["review"], 0)
        retry = NOW + timedelta(seconds=REVIEW_RETRY_SECONDS)
        assert await review.next_admission(UNIT, NOW, retry) == (retry, "review_retry")
        early = retry - timedelta(seconds=1)
        assert await review.next_admission(UNIT, NOW, early) == (retry, "review_stranded")
    await review(retry)
    assert model.turn == 1 and "Generated prediction" in model.prompt()


async def test_ungraded_rows_take_turns_and_a_lesson_shows_its_tally(scenario):
    tally = await lesson(scenario)
    end = AT + timedelta(seconds=2)
    for row in ("guess-1", "guess-2"):
        await scenario.claim(row, part="guess", prediction="Generated", window_end=end)
    await _bind_review_subject(scenario, "guess-1", "guess-2")
    await scenario.item("in-window", at=AT + timedelta(seconds=1))
    now = await scenario.now()
    model = WakeModel([])
    review = _review(scenario, model)
    for run in range(4):
        await review(now + timedelta(seconds=REVIEW_RETRY_SECONDS * run))
    assert _shown(model) == [["lesson"], ["guess-1"], ["guess-2"], ["lesson"]]
    lesson_docket, *guess_dockets, _ = [call[0]["content"][0]["text"] for call in model.seen]
    assert re.search(r"\[[0-9a-f]+\][^\n]*contradiction 1", lesson_docket)
    assert tally["graph_id"] not in lesson_docket and "in-window" not in lesson_docket
    for row, docket in zip(("guess-1", "guess-2"), guess_dockets, strict=True):
        assert re.search(rf'evidence_for="{row}">\s*\[in-window\]', docket)
    assert await grade_rows(scenario) == []


async def test_review_grades_a_guess_and_evidence_older_than_its_default_window(scenario):
    now = await scenario.now()
    start = now - timedelta(days=366)
    await scenario.claim("old-guess", part="guess", prediction="Generated old prediction",
                         asserted_at=start, occurred_at=start + timedelta(hours=1),
                         window_end=now - timedelta(seconds=1))
    await _bind_review_subject(scenario, "old-guess")
    await scenario.item("old-evidence", at=start + timedelta(minutes=1))
    model = _model("old-guess", "refuted", "old-evidence")
    review = _review(scenario, model)
    await review(now)

    assert model.turn == 2
    assert "Generated old prediction" in model.prompt() and "old-evidence" in model.prompt()
    assert [row.grade for row in await grade_rows(scenario)] == ["refuted"]


@pytest.mark.parametrize("has_home", [True, False])
async def test_one_review_covers_the_unit(scenario, has_home):
    rooms = tuple(replace(room, home_room=has_home and room.primary_id == ROOM)
                  for room in scenario.policy.rooms())
    scenario.policy = replace(scenario.policy, conversations=rooms, _by_id={
        (room.platform, room.primary_id): room for room in rooms
    })
    assert (UNIT in scenario.policy.home_rooms()) is has_home
    expected = set()
    for name, origin in (("first", ROOM), ("second", f"signal:{OTHER_ROOM}"), ("unit", None)):
        lesson_id, guess_id = f"{name}-lesson", f"{name}-guess"
        await scenario.claim(lesson_id, part="lesson", origin_room=origin)
        await ended(scenario, f"{name}-leak", "leaked", lesson=lesson_id, origin_room=origin)
        await scenario.claim(guess_id, part="guess", prediction="Generated", window_end=AT,
                             origin_room=origin)
        expected.update((lesson_id, guess_id))
    await _tick(scenario.engine, NOW)
    model = WakeModel([])
    review = _review(scenario, model)
    now = await scenario.now()
    for run in range(len(expected)):
        await review(now + timedelta(seconds=REVIEW_RETRY_SECONDS * run))

    assert sorted(_shown(model)) == sorted([row] for row in expected)


@pytest.mark.parametrize("direct_origin", [DM, f"signal:{DM}"])
async def test_a_direct_rooms_rows_are_reviewed_apart(scenario, direct_origin):
    await guess(scenario)
    await scenario.claim("direct-guess", part="guess", prediction="Direct fixture prediction",
                         asserted_at=AT - timedelta(minutes=15), window_end=AT,
                         origin_room=direct_origin)
    await scenario.claim("unplaced-guess", part="guess", prediction="Unplaced fixture prediction",
                         window_end=AT, origin_room="absent-fixture-room")
    await _bind_review_subject(scenario, "guess", "direct-guess", person=OTHER)
    await scenario.item("unit-evidence", room=OTHER_ROOM, person=OTHER)
    await scenario.item(
        "direct-evidence", "Sealed fixture evidence", room=DM, dm=True, person=OTHER,
    )
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_read", {"id": "direct-evidence"})])])
    review = _review(scenario, model)
    await review()
    first_pass = json.dumps(model.seen)
    assert len(_tool_results(model)) == 1
    await review(NOW + timedelta(seconds=REVIEW_RETRY_SECONDS))
    direct = model.seen[-1][0]["content"][0]["text"]

    assert "Generated prediction" in model.prompt() and "unit-evidence" in model.prompt()
    assert "Direct fixture prediction" not in first_pass and "direct-evidence" not in model.prompt()
    assert "Sealed fixture evidence" not in first_pass
    assert "Direct fixture prediction" in direct and "direct-evidence" in direct
    assert "Generated prediction" not in direct
    assert "Unplaced fixture prediction" not in first_pass + direct


async def test_a_grade_keeps_the_lineage_of_the_guess_it_grades(scenario):
    limit = unresolved(f"signal:{ROOM}")
    await scenario.claim("guess", part="guess", prediction="Generated prediction", window_end=AT,
                         asserted_at=AT - timedelta(minutes=15),
                         lineage=Lineage.of({ROW: (limit,)}).to_json())
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")

    grade = {"op": "create_claim", "part": "grade", "target": "guess", "grade": "refuted",
             "content": "Generated assessment", "citations": ["later"], **BASIS}
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [grade]})])])
    await _review(scenario, model)()

    async with scenario.engine.connect() as conn:
        [stored] = (await conn.execute(sa.select(
            CLAIM.c.grade, CLAIM.c.lineage,
        ).where(CLAIM.c.part == "grade"))).all()
    assert stored.grade == "refuted"
    assert limit in Lineage.from_json(stored.lineage).entries()


async def test_review_retry_bound_holds_across_rooms_in_one_unit(scenario):
    await guess(scenario)
    await scenario.claim("other-guess", part="guess", prediction="Other room prediction",
                         window_end=AT, origin_room=OTHER_ROOM)
    model = WakeModel([])
    review = _review(scenario, model)
    await review()
    assert _shown(model) == [["guess"]]
    await review(NOW + timedelta(seconds=1))
    assert model.turn == 1
    await review(NOW + timedelta(seconds=REVIEW_RETRY_SECONDS))
    assert _shown(model) == [["guess"], ["other-guess"]]


async def test_unit_review_grants_preserve_the_retry_bound_and_rotate_rooms(scenario):
    await guess(scenario)
    await scenario.claim("busy-first", part="guess", prediction="Busy room prediction",
                         window_end=AT, origin_room=DM)
    model = WakeModel([])
    review = _review(scenario, model)
    await review()
    assert "Generated prediction" in model.prompt()
    for minute in range(1, 7):
        tick = NOW + timedelta(minutes=minute)
        await review(tick)
        assert model.turn == minute, f"unchanged due set at minute {minute}"
        await scenario.claim(f"busy-{minute}", part="guess", prediction="Busy room prediction",
                             asserted_at=tick, window_end=tick, origin_room=DM)
        await review(tick)
        assert model.turn == minute + 1, f"changed due set at minute {minute}"
    latest = NOW + timedelta(minutes=6)
    await review(latest + timedelta(seconds=REVIEW_RETRY_SECONDS - 1))
    assert model.turn == 7
    await review(latest + timedelta(seconds=REVIEW_RETRY_SECONDS))
    assert model.turn == 8

    # The unit's guess returns when its own five minutes are up, though the direct room stays busy.
    prompts = [call[0]["content"][0]["text"] for call in model.seen]
    unit = [i for i, prompt in enumerate(prompts) if "Generated prediction" in prompt]
    assert unit == [0, 5]
    assert [i for i, prompt in enumerate(prompts) if "Busy room prediction" not in prompt] == unit


async def test_review_records_the_tally_refreshed_between_due_read_and_docket(
    scenario, monkeypatch,
):
    before = await lesson(scenario)
    read_targets = wire.SqlReviewTargets.due_review_targets
    refreshed = None

    async def refresh_after_read(store, unit, now):
        nonlocal refreshed
        targets = await read_targets(store, unit, now)
        if refreshed is None:
            assert [(target.graph_id, target.revision) for target in targets] == [
                ("lesson", before["asserted_at"]),
            ]
            refreshed = await changed_tally(scenario, "refresh-during-docket")
            assert refreshed["asserted_at"] > before["asserted_at"]
        return targets

    monkeypatch.setattr(wire.SqlReviewTargets, "due_review_targets", refresh_after_read)
    judge = WakeModel([])
    review = _review(scenario, judge)
    now = await scenario.now()
    await review(now)

    assert refreshed is not None and judge.turn == 1
    assert 'contradiction 2' in judge.prompt()
    assert refreshed["asserted_at"].isoformat(timespec="minutes") in judge.prompt()
    await review(now + timedelta(seconds=1))
    assert await grade_rows(scenario) == []
    assert judge.turn == 1, f"{judge.turn} judge calls for the same tally revision"

    later = await changed_tally(scenario, "refresh-after-dispatch")
    await review(now + timedelta(seconds=2))
    assert judge.turn == 2
    prompt = judge.seen[1][0]["content"][0]["text"]
    assert 'contradiction 3' in prompt
    assert later["asserted_at"].isoformat(timespec="minutes") in prompt


@pytest.mark.parametrize("supports", [2, 3])
async def test_review_caps_counted_verdicts_and_keeps_the_contradiction(scenario, supports):
    await scenario.claim("lesson", part="lesson", asserted_at=AT - timedelta(hours=1))
    # The contradiction sorts last by graph id, so the capped case depends on priority.
    verdict_ids = sorted(
        (f"ending-{i}" for i in range(supports + 1)),
        key=lambda id_: aggregate_graph_id("intention_verdict", (id_,), None),
    )
    *support_ids, leak = verdict_ids
    await ended(scenario, leak, "leaked", lesson="lesson")
    for support in support_ids:
        await intention(scenario, support, state="ended", ending="achieved", ended_at=NOW)
        await resting(scenario, support, "lesson")
    await _tick(scenario.engine, NOW)
    tally = (await tally_rows(scenario))["lesson"]
    assert (tally["support"], tally["contradiction"]) == (supports, 1)
    verdicts = await _verdicts(scenario.engine)
    contradiction = verdicts[leak]["graph_id"]
    shown = set()

    class CiteShownVerdict(WakeModel):
        async def stream(self, *args, **kwargs):
            if self.turn == 0:
                prompt = args[0][0]["content"][0]["text"]
                handles = re.findall(r"\[([0-9a-f]+)\] [^\n]*Intention ", prompt)
                verdict_handles = {
                    verdict["graph_id"]: handle
                    for verdict in verdicts.values() for handle in handles
                    if verdict["graph_id"].split(":")[1].startswith(handle)
                }
                shown.update(verdict_handles)
                operation = json.loads(self._inputs[0])
                operation["operations"][0]["citations"] = [verdict_handles[contradiction]]
                self._inputs[0] = json.dumps(operation)
            async for event in super().stream(*args, **kwargs):
                yield event

    model = _model("lesson", "weakened", contradiction, model=CiteShownVerdict)
    review = _review(scenario, model)
    await review(await scenario.now())

    assert model.turn >= 1
    assert 'contradiction 1' in model.prompt()
    assert contradiction in shown and len(shown) == 3
    assert all(verdict["graph_id"] not in model.prompt() for verdict in verdicts.values())
    assert [row.grade for row in await grade_rows(scenario)] == ["weakened"]


async def test_guess_profile_renders_its_refuted_grade(scenario):
    await guess(scenario)
    await scenario.entity("nora-profile", pointer_kind="nora", pointer_ref="nora")
    await write_edge(scenario, "guess", "nora-profile", "about")
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    review = _review(scenario, _model("guess", "refuted", "later"))
    await review()
    assembled = await _assembler(scenario).assemble("wake", WakeInput(()), (), SCOPE, NOW)
    profile = next(block for block in assembled.blocks if block.name == "profiles")
    assert "guess" in str(profile.body)
    assert "Graded refuted" in str(profile.body)


@pytest.mark.parametrize("part", ["lesson", "skill"])
async def test_weakened_grade_publishes_dependency_on_the_lesson_or_skill(scenario, part):
    tally = await lesson(scenario, part)
    now = await scenario.now()
    model = _model("lesson", "weakened", tally["graph_id"])
    review = _review(scenario, model)
    await review(now)
    [grade] = await grade_rows(scenario)
    assert "contradiction" in model.prompt() and "first-leak" in model.prompt()
    stimuli = [entry for entry in await SqlGraphStimuli(scenario.engine).read(UNIT)
               if entry.kind == "dependency" and entry.source == "review"]
    assert [(stimulus.graph_id, stimulus.occurrence) for stimulus in stimuli] == [
        ("lesson", grade.id),
    ]
    assert await wire.SqlReviewTargets(scenario.engine).due_review_targets(UNIT, now) == ()
    assembler = _assembler(scenario)
    data = WakeInput(tuple(stimuli))
    assembled = await assembler.assemble("wake", data, (), SCOPE, await scenario.now())
    agenda = next(block for block in assembled.blocks if block.name == "changes")
    assert "[lesson]" in str(agenda.body)
    assert [s.graph_id for s in assembled.agenda_stimuli] == ["lesson"]


def test_review_fails_startup_when_the_resolved_judge_is_the_writer(example_config):
    metrics = Metrics()
    cfg = example_config.model_copy(update={
        "cognition": example_config.cognition.model_copy(update={"enabled": True}),
        "judge": example_config.judge.model_copy(update={
            "model": "generated-configured-judge",
        }),
        "model_routes": {
            "lesson_check": ModelRoute(model="generated-shared-model"),
            "dreamer": ModelRoute(model="generated-shared-model"),
        },
    })
    instructions = DreamerInstructions(Path("nora/prompts/reflection"), metrics=metrics)
    with pytest.raises(StartupError, match="independent model"):
        build_review_runner(
            cfg, instructions, None, lambda _purpose: object(), metrics,
        )
