"""Run the scheduled judge through its real tools and scoped Postgres reads."""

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
from nora.domain.lineage import (
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
    unresolved,
)
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_EXCHANGE, REGISTRY
from nora.infra.sql.graph_revocation_schema import GRAPH_RESTORE_REVOCATION
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_BUILD
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ReviewInput, WakeInput, wire
from nora.memory.adapters.pass_assembly import PassAssembler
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

    tick.next_admission = review.next_admission
    return tick


def _grade(target, outcome, citation, *, op="create_claim"):
    operation = {"op": op, "part": "grade", "target": target, "grade": outcome,
                 "content": "Generated assessment", "citations": [citation], **BASIS}
    return "graph_propose", {"operations": [operation]}


def _model(target, outcome, citation, *, model=WakeModel):
    return model([ScriptedTurn(tool_calls=[_grade(target, outcome, citation)])])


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


async def test_a_judge_that_runs_out_of_turns_keeps_the_grades_it_finished(scenario):
    await guess(scenario)
    await scenario.claim("other", part="guess", prediction="Another prediction",
                         window_end=AT, asserted_at=AT - timedelta(days=1))
    await _bind_review_subject(scenario, "guess", "other")
    await scenario.item("later")
    model = WakeModel([
        ScriptedTurn(tool_calls=[_grade("guess", "refuted", "later")]),
        ScriptedTurn(tool_calls=[("graph_read", {"id": "other"})]),
        ScriptedTurn(tool_calls=[_grade("other", "refuted", "later")]),
    ])
    await _review(scenario, model, turns=2)()
    assert model.turn == 2
    [stored] = await grade_rows(scenario)
    assert tuple(stored)[1:] == ("refuted", "scripted-judge")
    anchors = await reader(scenario).build(declaration("review"), ReviewInput(), SCOPE, NOW)
    assert anchors.review_due == ("other",)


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
    await scenario.exchange(
        "afterwards", at=AT + timedelta(seconds=30), room=OTHER_ROOM, person=OTHER,
    )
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


def _docket(model) -> dict[str, list[str]]:
    """The first docket's items by role."""
    items: dict[str, list[str]] = {}
    for item in re.findall(r"<item .*?</item>", model.seen[0][0]["content"][0]["text"], re.DOTALL):
        items.setdefault(re.search(r'role="(\w+)"', item)[1], []).append(item)
    return items


async def _stay(scenario, graph_id: str, at) -> None:
    lineage = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json()
    ms = int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=ms, detail={},
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=UNIT, kind="aggregate", table_name="presence_stays",
        ))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
            started_ts=ms, ended_ts=ms + 1000, lat=1.0, lng=2.0, radius_m=5.0, fix_count=2,
            build_id=build, build_lineage=lineage, lineage=lineage, graph_id=graph_id, unit=UNIT,
            exposure="location", identities=[PERSON], occurred_at=at, asserted_at=at,
            valid_from=at, valid_to=at,
        ))


async def test_the_first_proposal_saves_expired_from_the_record_the_docket_shows(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("early", at=AT - timedelta(minutes=2))
    await scenario.item("late", at=AT - timedelta(minutes=1))
    await health_sample(scenario, "up")
    await scenario.exchange(
        "afterwards", "Generated later talk", at=AT + timedelta(seconds=30), person=OTHER,
    )
    model = _model("guess", "expired", "afterwards")
    await _review(scenario, model)()

    assert [answer["status"] for answer in _proposed(model)] == ["ok"]
    assert [row.grade for row in await grade_rows(scenario)] == ["expired"]
    docket = _docket(model)
    [record] = docket["source_was_working"]
    assert 'source_checked_for="guess"' in record and "[afterwards]" in record
    assert "the signal source was working after the window ended" in record
    assert "does not show whether what was predicted happened" in record
    assert "Generated later talk" not in model.prompt()
    assert "source_check=" not in docket["claim_to_review"][0]
    assert ["early" in item or "late" in item for item in docket["evidence"]] == [True, True]


@pytest.mark.parametrize(("case", "shown"), [
    ("readable", True), ("source_down", False), ("before_the_window_ended", False),
    ("began_before_the_window_ended", False), ("another_room", False),
    ("operator_only", False), ("rests_on_posts", False),
    ("drawn_from_a_room", True), ("drawn_from_a_direct_room", False),
])
async def test_the_docket_shows_a_source_record_only_when_one_proves_the_guess_can_expire(
    scenario, case, shown,
):
    direct = case == "drawn_from_a_direct_room"
    source = {
        "rests_on_posts": LineageEntry(SOCIAL, PERSON),
        "drawn_from_a_room": message(f"signal:{ROOM}"),
        "drawn_from_a_direct_room": message(f"signal:{DM}"),
    }.get(case)
    await scenario.claim(
        "guess", part="guess", prediction="Generated prediction", window_end=AT,
        asserted_at=AT - timedelta(minutes=15),
        origin_room=None if case.startswith("drawn_from") else ROOM,
        **({"lineage": Lineage.of({ROW: (source,)}).to_json()} if source else {}),
    )
    await health_sample(
        scenario, "down" if case == "source_down" else "up", at=AT - timedelta(minutes=5),
    )
    await scenario.exchange(
        "record", room=DM if direct else OTHER_ROOM if case == "another_room" else ROOM,
        dm=direct, person=OTHER, exposure="operator" if case == "operator_only" else "external",
        at=AT + timedelta(seconds=-30 if case == "before_the_window_ended" else 30),
    )
    if case == "began_before_the_window_ended":
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(GRAPH_EXCHANGE).values(
                first_ts=int((AT - timedelta(seconds=30)).timestamp() * 1000),
            ))
    model = WakeModel([])
    await _review(scenario, model)()

    docket = _docket(model)
    [target] = docket["claim_to_review"]
    assert ("source_was_working" in docket) is shown
    assert ("[record]" in model.prompt()) is shown
    assert ('source_check="no record found' in target) is not shown


async def test_a_source_record_is_never_talk_that_was_taken_back(scenario):
    await guess(scenario)
    await health_sample(scenario, "up")
    taken_back = await scenario.exchange("taken-back", at=AT + timedelta(seconds=10))
    await scenario.exchange("afterwards", at=AT + timedelta(minutes=30))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="graph", key_value=taken_back,
        ))
    model = _model("guess", "expired", "afterwards")
    await _review(scenario, model)()

    assert "taken-back" not in model.prompt()
    assert [row.grade for row in await grade_rows(scenario)] == ["expired"]


@pytest.mark.parametrize(("health", "graded"), [("up", ["expired"]), ("down", [])])
async def test_a_guess_that_rests_on_place_data_is_shown_only_a_place_record(
    scenario, health, graded,
):
    await scenario.claim(
        "guess", part="guess", prediction="Generated prediction", window_end=AT,
        asserted_at=AT - timedelta(minutes=15),
        lineage=Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json(),
    )
    await health_sample(scenario, "up")
    await health_sample(scenario, health, source="presence", scope="generated-circle")
    await scenario.exchange("talk", at=AT + timedelta(seconds=10))
    await _stay(scenario, "place-record", AT + timedelta(seconds=20))
    model = _model("guess", "expired", "place-record")
    await _review(scenario, model)()

    assert [row.grade for row in await grade_rows(scenario)] == graded
    records = _docket(model).get("source_was_working", [])
    assert ["[place-record]" in item for item in records] == [True] * len(graded)
    assert "[talk]" not in model.prompt()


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


async def test_two_review_ticks_page_guesses_and_show_the_lesson_with_its_tally(scenario):
    tally = await lesson(scenario)
    end = AT + timedelta(seconds=2)
    for i in range(60):
        await scenario.claim(f"guess-{i:02}", part="guess", prediction="Generated", window_end=end)
    await _bind_review_subject(scenario, *(f"guess-{i:02}" for i in range(60)))
    await scenario.item("in-window", at=AT + timedelta(seconds=1))
    now = await scenario.now()
    model = WakeModel([])
    review = _review(scenario, model)
    for tick in (now, now + timedelta(seconds=REVIEW_RETRY_SECONDS)):
        await review(tick)
    assert len(model.seen) == 2
    dockets = [re.findall(r"<item [^>]+>.*?</item>", call[0]["content"][0]["text"], re.DOTALL)
               for call in model.seen]
    assert any('role="claim_to_review"' in item and "[lesson]" in item for item in dockets[0])
    assert any(
        re.search(r"\[[0-9a-f]+\]", item) and 'contradiction 1' in item
        for item in dockets[0]
    )
    assert all(tally["graph_id"] not in item for item in dockets[0])
    pages = []
    for items in dockets:
        guesses = {id_ for item in items if 'role="claim_to_review"' in item
                   for id_ in re.findall(r"\bguess-\d\d\b", item)}
        assert guesses and any("in-window" in item
                               and set(re.findall(r"\bguess-\d\d\b", item)) == guesses
                               for item in items)
        pages.append(guesses)
    assert pages[0].isdisjoint(pages[1])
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
    await review(await scenario.now())

    assert model.turn == 1
    targets = re.findall(r'role="claim_to_review"[^>]*>\s*\[([\w-]+)\]', model.prompt())
    assert set(targets) == expected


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
    assert model.turn == 1 and "Other room prediction" in model.prompt()
    assert "Generated prediction" in model.prompt()
    await review(NOW + timedelta(seconds=1))
    assert model.turn == 1
    await review(NOW + timedelta(seconds=REVIEW_RETRY_SECONDS))
    assert model.turn == 2 and "Generated prediction" in model.seen[1][0]["content"][0]["text"]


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
