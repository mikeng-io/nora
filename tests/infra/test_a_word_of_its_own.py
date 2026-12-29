"""A plan or a deed of Nora's own says what was sent and what came of it, to whoever may read it."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LiveRoom, RoomFacts, message
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_DEED,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGE_REACTION, MESSAGES
from nora.memory import ActAuthority, ActEnvelope, Outcome, ReadingRoom, act_pass, settle_pass
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.domain.acts import Act, ActIdentity
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention, refuse_count

NOW = AT + timedelta(days=4)
WORD, REPLY = "Did you get the four tickets?", "You need not ask each time"
NOBODY = "Nobody quoted it, put an emoji on it or went on in that talk"
PRIVATE = ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER})))
GROUP = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
WHOLE_UNIT = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)


def after(minutes: float):
    return AT + timedelta(minutes=minutes)


async def said(scenario, key, text, at, *, room=ROOM, person=PERSON, **fields):
    await scenario.item(key, text, room=room, dm=room == DM, person=person, at=at,
                        origin_room=f"signal:{room}", **fields)


async def spoke(scenario, plan, *, room=ROOM, words=(WORD,), at=AT) -> str:
    """Nora carries `plan` out: the act, its message and the deed of the pass."""
    _, store = wiring(scenario, clock=lambda: at)
    key = f"signal:{room}"
    context = replace(CONTEXT, pass_id=f"proactive:{plan}", room=key, occasion="proactive")
    authority = ActAuthority(UNIT, intention=plan, room=key, pass_context=context)
    due = {"unit": UNIT, "kind": "intention_due", "graph_id": plan, "occurrence": ""}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS).values(
            **due, eligible_at=at, source="intention"))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            **due, claimant="proactive", pass_id=context.pass_id, state="claimed", claimed=at))
    with act_pass(authority, ActEnvelope(store)):
        for number, text in enumerate(words):
            act = Act(ActIdentity("platform.reply", context.pass_id, number), "delivery", key,
                      authority, "unknown", fulfils=True)
            assert await store.reserve(act)
            await store.observe(act, Outcome("done"))
            await said(scenario, f"{plan}-word-{number}", text, at + timedelta(seconds=number),
                       room=room, person=None, is_nora=1, delivery_status="sent",
                       raw_json=json.dumps({"tag_id": context.pass_id, "source": "tool"}))
        await store.append_pass(authority, "expression", ["Reply already sent"])
        await settle_pass()
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(GRAPH_DEED.c.graph_id).where(
            GRAPH_DEED.c.pass_id == context.pass_id))


async def settled(scenario, plan="plan", **fields):
    await intention(scenario, plan, state="ended", ending="leaked", ended_at=after(60),
                    **{"content": "Ask about the tickets", "exposure": "external", **fields})


async def told(scenario, *keys, read=READ) -> dict[str, str]:
    result = await scenario.service().retrieve(
        read, references(*keys), replace(BOUNDS, depth=0), now=NOW)
    rows = [row for row in result.rows if row.graph_id in keys]
    here = RoomFacts("signal", frozenset({read.conversation_id}), UNIT, None)
    lines = render_graph_rows(rows, now=NOW, reading_room=here, dm_rooms=frozenset(
        {DM, f"signal:{DM}"}), handles={
            key: key for row in rows for key in (*row.shown_ids(), *(
                x for edge in row.edges for x in (edge.source, edge.target)), *(
                cite.graph_id for cite in row.evidence))})
    return dict(zip((row.graph_id for row in rows), lines.split("\n"), strict=True))


async def reacted(scenario, word, emoji):
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == word))
        await conn.execute(sa.insert(REGISTRY).values(id="emoji", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_REACTION).values(
            graph_id="emoji", unit=UNIT, message_id=native, sender_id="fixture", person_id=PERSON,
            emoji=emoji, ts=int(after(2).timestamp() * 1000), origin_room=f"signal:{ROOM}",
            created_at=after(2).isoformat(), occurred_at=after(2), asserted_at=after(2)))


async def test_a_settled_plan_says_what_was_sent_and_how_the_talk_went_on(scenario):
    await settled(scenario)
    deed = await spoke(scenario, "plan")
    await said(scenario, "reply", REPLY, after(5))
    await said(scenario, "more", "I would have told", after(7))
    lines = await told(scenario, "plan", deed)
    assert (f"Sent at 2026-11-01T12:00+00:00 [plan-word-0] “{WORD}” Next in that talk, {PERSON} "
            f"[reply] “{REPLY}” Then, {PERSON} [more] “I would have told”") in lines["plan"]
    assert lines[deed].endswith("Proactive pass: something was sent. Carried out [plan].")


async def test_a_deed_whose_plan_is_not_here_says_it_itself(scenario):
    await intention(scenario, "plan")
    deed = await spoke(scenario, "plan", words=(WORD, "I can look again"))
    await said(scenario, "reply", REPLY, after(5))
    line = (await told(scenario, deed))[deed]
    assert line.index(WORD) < line.index("I can look again") < line.index(REPLY)


async def test_a_plan_that_ended_as_a_new_version_says_it_too(scenario):
    await intention(scenario, "first")
    await spoke(scenario, "first")
    await settled(scenario, replaces="first")
    assert WORD in (await told(scenario, "plan"))["plan"]


async def test_a_quote_and_an_emoji_are_told_as_what_they_are(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "quote", REPLY, after(600), quoted_ts=int(AT.timestamp() * 1000))
    await reacted(scenario, "plan-word-0", "❤️")
    line = (await told(scenario, "plan"))["plan"]
    assert f"Quoting it at 2026-11-01T22:00+00:00, {PERSON} [quote] “{REPLY}”" in line
    assert "Emoji on it ❤️" in line and "in that talk" not in line


async def test_that_nobody_answered_is_said_with_the_next_words_in_the_room(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "later", "Who has the umbrella", after(40))
    line = (await told(scenario, "plan"))["plan"]
    assert (f"{NOBODY}. Next in that room at 2026-11-01T12:40+00:00, {PERSON} [later] "
            "“Who has the umbrella”") in line


async def test_what_follows_another_word_of_noras_is_no_answer_to_this_one(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await intention(scenario, "next")
    await spoke(scenario, "next", words=("Rain tomorrow",), at=after(3))
    await said(scenario, "reply", "Thanks for the rain", after(5))
    line = (await told(scenario, "plan"))["plan"]
    assert line.endswith(f"{NOBODY} before you spoke again.")


async def test_what_may_not_be_read_is_neither_told_nor_called_silence(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "kept", REPLY, after(5), exposure="operator")
    await said(scenario, "after-it", "Quite right", after(6))
    line = (await told(scenario, "plan"))["plan"]
    assert line.endswith(f"“{WORD}”")


@pytest.mark.parametrize(("room", "own", "other"), [
    (OTHER_ROOM, GROUP, PRIVATE), (DM, PRIVATE, GROUP),
], ids=["said-in-the-group", "said-in-private"])
async def test_what_was_said_in_one_room_is_told_in_no_other(scenario, room, own, other):
    """The plan may be read in the group and in a member's private chat; the words only there."""
    group = f"signal:{OTHER_ROOM}"
    await settled(scenario, origin_room=group, owed_to="nora", identities=[],
                  lineage=Lineage.of({ROW: (message(group),)}).to_json())
    await spoke(scenario, "plan", room=room)
    await said(scenario, "reply", REPLY, after(5), room=room, person=OTHER)
    here = (await told(scenario, "plan", read=own))["plan"]
    assert WORD in here and f"{OTHER} [reply] “{REPLY}”" in here
    there = (await told(scenario, "plan", read=other))["plan"]
    assert "Ask about the tickets" in there
    for trace in ("Sent", WORD, "plan-word", REPLY, "reply", OTHER, "Next", "Nobody", "Emoji"):
        assert trace not in there, trace


async def test_a_reflection_is_told_the_room_of_a_plan_that_has_none(scenario):
    await settled(scenario, origin_room=None)
    await spoke(scenario, "plan")
    line = (await told(scenario, "plan", read=WHOLE_UNIT))["plan"]
    assert "Sent in room:" in line and WORD in line


async def test_a_plan_stays_readable_when_what_came_of_it_cannot_be_read(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    with refuse_count(scenario.engine, "strpos"):
        line = (await told(scenario, "plan"))["plan"]
    assert "Ask about the tickets" in line and "Sent" not in line and "Nobody" not in line
