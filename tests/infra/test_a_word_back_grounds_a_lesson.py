"""What a member says next in a talk after what Nora sent for a plan may ground a lesson."""

import json
from dataclasses import replace

import pytest

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import PersonRef
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import ActAuthority, ActEnvelope, Outcome, act_pass
from nora.memory.adapters.query_engine_ranges import said_next
from nora.memory.app.admission import Stored, Unavailable
from nora.memory.domain.acts import Act, ActIdentity
from nora.memory.domain.admission import Refusal
from nora.persons import Persons
from tests.infra.test_a_word_of_its_own import (
    NOBODY,
    UNREAD,
    after,
    deleted,
    edited,
    said,
    settled,
    spoke,
    told,
)
from tests.infra.test_lesson_admission import LessonChecker, admit, correction, service
from tests.infra.test_lesson_admission import lesson_setup as lesson_setup
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import AT, DM, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import refuse_count

THIN = Refusal("thin_evidence", "citations")


async def line(scenario, key, minutes, text="You need not ask each time", *, bot=False, **fields):
    """A plain message that tags and quotes nobody. What a bot says wakes no reflection."""
    await said(scenario, key, text, after(minutes), **fields)
    if not bot:
        await SqlGraphStimuli(scenario.engine).append(GraphStimulus(
            fields.get("unit", UNIT), "new_item", key, after(minutes), "messages"))


async def answered(scenario, minutes, room=ROOM):
    """Nora answers somebody: an act that no plan of Nora's own stands behind."""
    context = replace(CONTEXT, pass_id=f"called:{minutes}", room=f"signal:{room}")
    authority = ActAuthority(UNIT, room=context.room, pass_context=context)
    _, store = wiring(scenario, clock=lambda: after(minutes))
    with act_pass(authority, ActEnvelope(store)):
        act = Act(ActIdentity("platform.reply", context.pass_id, 0), "delivery", context.room,
                  authority, "unknown", fulfils=True)
        assert await store.reserve(act)
        await store.observe(act, Outcome("done"))
    await said(scenario, f"answer-{minutes}", "At eight", after(minutes), room=room, person=None,
               is_nora=1, delivery_status="sent",
               raw_json=json.dumps({"tag_id": context.pass_id, "source": "tool"}))


@pytest.fixture
async def spoken(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")


@pytest.mark.parametrize("wrong", [
    "an answer", "after an answer", "another talk", "minute eleven", "before it", "to another",
    "a bot", "a stranger", "one who left", "another room", "a private chat", "never arrived",
    "nora", "deleted", "after a deleted word",
])
async def test_what_is_no_word_back_grounds_no_lesson(scenario, wrong):
    await scenario.entity("nora-pointer", pointer_kind="nora", pointer_ref="nora")
    known = {person: PersonRef(person, "Generated") for person in (PERSON, OTHER, "gone")}
    checker = LessonChecker()
    svc = service(replace(scenario, persons=Persons(known, {})), checker)
    await settled(scenario)
    if wrong == "an answer":
        await answered(scenario, 0)
    else:
        await spoke(scenario, "plan", status="failed" if wrong == "never arrived" else "sent",
                    room=DM if wrong == "a private chat" else ROOM)
    if wrong == "after an answer":
        await answered(scenario, 2)
    minutes = {"minute eleven": 11, "another talk": 300, "before it": -1}.get(wrong, 5)
    await line(scenario, "reply", minutes, bot=wrong == "a bot", **{
        "to another": {"quoted_ts": int(after(3).timestamp() * 1000)},
        "a stranger": {"person": "fixture-stranger"}, "one who left": {"person": "gone"},
        "another room": {"room": OTHER_ROOM, "person": OTHER},
        "a private chat": {"room": DM, "person": OTHER},
        "nora": {"is_nora": 1, "delivery_status": "sent"},
    }.get(wrong, {}))
    if wrong in ("deleted", "after a deleted word"):
        await deleted(scenario, "reply" if wrong == "deleted" else "plan-word", after(9))
    refused = await admit(svc, ("reply",))
    assert refused == (Refusal("echo", "citations") if wrong == "nora" else THIN)
    assert checker.calls == []


@pytest.mark.parametrize("text", [
    "You need not ask each time",
    # Code admits these too: whether a line corrects anything is Nora's to understand.
    "Thanks", "Ben, did you bring the umbrella?",
])
async def test_what_a_member_says_next_may_ground_a_lesson(scenario, lesson_setup, spoken, text):
    svc, checker = lesson_setup
    await line(scenario, "reply", 5, text)
    assert isinstance(await admit(svc, ("reply", "plan-word")), Stored)
    assert len(checker.calls) == 1


async def test_a_talk_goes_on_until_it_pauses_or_nora_speaks_again(scenario, spoken):
    """Of a long one the first four lines count, as only they are told."""
    await spoke(scenario, "plan", word="again", at=after(12))
    for key, minutes in (("one", 4), ("two", 11.5), ("three", 21), ("four", 30), ("five", 31),
                         ("six", 32), ("seven", 33), ("late", 44)):
        await line(scenario, key, minutes)
    keys = ("one", "two", "three", "four", "five", "six", "seven", "late")
    async with scenario.engine.connect() as conn:
        assert await said_next(conn, UNIT, keys) == set(keys[:6])


@pytest.mark.parametrize(("between", "view"), [
    ({"quoted_ts": int(after(3).timestamp() * 1000)}, f"{NOBODY}. Next in that room at "),
    ({"bot": True}, "Next in that talk, "),
    ("deleted", f"Next in that talk: {UNREAD}."),
])
async def test_what_is_no_part_of_the_talk_does_not_carry_it_on(
        scenario, lesson_setup, spoken, between, view):
    """Eight minutes after the word, and the member's own line seven after that."""
    svc, checker = lesson_setup
    await line(scenario, "between", 8, **(between if between != "deleted" else {}))
    if between == "deleted":
        await deleted(scenario, "between", after(9))
    await line(scenario, "reply", 15)
    assert await admit(svc, ("reply",)) == THIN
    assert checker.calls == []
    shown = (await told(scenario, "plan"))["plan"]
    assert view in shown
    assert ("between" in shown, "reply" in shown) == ("bot" in between, "quoted_ts" in between)


@pytest.mark.parametrize("key", ["reply", "between", "plan-word"])
@pytest.mark.parametrize(("minutes", "stored"), [(20, True), (40, False)])
async def test_a_deletion_counts_from_when_it_was_made(
        scenario, lesson_setup, spoken, key, minutes, stored):
    """Made after the lines it is about, and before or after the moment of the pass."""
    svc, _ = lesson_setup
    await line(scenario, "between", 8)
    await line(scenario, "reply", 15)
    await deleted(scenario, key, after(30))
    bind_sql_clock(scenario.engine, lambda: after(minutes))
    assert isinstance(await admit(svc, ("reply",)), Stored) is stored


async def test_a_member_who_left_and_a_picture_carry_the_talk_on(scenario, spoken):
    await line(scenario, "gone", 8, person="gone")
    await line(scenario, "picture", 16, "")
    await line(scenario, "reply", 24)
    async with scenario.engine.connect() as conn:
        assert await said_next(conn, UNIT, ("reply",)) == {"reply"}


async def test_only_cited_plain_messages_are_looked_up(scenario, lesson_setup, monkeypatch):
    svc, _ = lesson_setup
    asked = []

    async def said_next_of(self, unit, ids):
        asked.append(tuple(ids))
        return frozenset()

    monkeypatch.setattr("nora.memory.adapters.admission_store.SqlAdmissionStore.said_next",
                        said_next_of)
    await correction(scenario)
    assert isinstance(await admit(svc, ("correction",)), Stored)
    assert asked == []


async def test_what_comes_after_a_line_does_not_change_it(scenario, spoken):
    """A line is held against what stood before it, so a past clock finds the same."""
    await line(scenario, "reply", 5)
    await answered(scenario, 6)
    for number in range(5):
        await line(scenario, f"quote-{number}", 7 + number, quoted_ts=int(AT.timestamp() * 1000))
    async with scenario.engine.connect() as conn:
        assert await said_next(conn, UNIT, ("reply",)) == {"reply"}


@pytest.mark.parametrize("withheld", [{}, {"exposure": "internal"}])
async def test_an_edited_line_still_counts_as_a_tagged_one_does(
        scenario, lesson_setup, spoken, withheld):
    svc, _ = lesson_setup
    await line(scenario, "reply", 5)
    await edited(scenario, "reply", **withheld)
    assert isinstance(await admit(svc, ("reply",)), Stored)


async def test_a_word_in_one_unit_is_none_in_another_with_the_same_room(scenario, spoken):
    await line(scenario, "here", 5)
    await line(scenario, "there", 5 + 1 / 60, unit="second-unit")
    async with scenario.engine.connect() as conn:
        assert await said_next(conn, UNIT, ("here", "there")) == {"here"}
        assert await said_next(conn, "second-unit", ("here", "there")) == frozenset()


async def test_a_failed_read_refuses_nothing(scenario, lesson_setup, spoken):
    svc, checker = lesson_setup
    await line(scenario, "reply", 5)
    with refuse_count(scenario.engine, "strpos"):
        assert isinstance(await admit(svc, ("reply",)), Unavailable)
    assert checker.calls == []
