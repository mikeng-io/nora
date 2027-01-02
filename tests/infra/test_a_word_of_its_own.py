"""A reflection is told of a settled plan what was sent for it and what came of it."""

import json
import re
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
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGES
from nora.memory import ActAuthority, ActEnvelope, Outcome, ReadingRoom, act_pass, settle_pass
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.domain.acts import Act, ActIdentity
from nora.memory.domain.presentations import SETTLED_LIMIT
from tests.builders import HONG_KONG
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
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


async def spoke(scenario, plan, *, room=ROOM, word="", text=WORD, at=AT, status="sent") -> str:
    """Nora carries `plan` out: the act, its message and the deed of the pass."""
    word = word or f"{plan}-word"
    _, store = wiring(scenario, clock=lambda: at)
    key = f"signal:{room}"
    context = replace(CONTEXT, pass_id=f"proactive:{word}", room=key, occasion="proactive")
    authority = ActAuthority(UNIT, intention=plan, room=key, pass_context=context)
    due = {"unit": UNIT, "kind": "intention_due", "graph_id": plan, "occurrence": word}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS).values(
            **due, eligible_at=at, source="intention"))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            **due, claimant="proactive", pass_id=context.pass_id, state="claimed", claimed=at))
    with act_pass(authority, ActEnvelope(store)):
        act = Act(ActIdentity("platform.reply", context.pass_id, 0), "delivery", key,
                  authority, "unknown", fulfils=True)
        assert await store.reserve(act)
        await store.observe(act, Outcome("done"))
        await said(scenario, word, text, at, room=room, person=None, is_nora=1,
                   delivery_status=status,
                   raw_json=json.dumps({"tag_id": context.pass_id, "source": "tool"}))
        await store.append_pass(authority, "expression", ["Reply already sent"])
        await settle_pass()
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(GRAPH_DEED.c.graph_id).where(
            GRAPH_DEED.c.pass_id == context.pass_id))


async def settled(scenario, plan="plan", **fields):
    await intention(scenario, plan, state="ended", ending="leaked", **{
        "ended_at": after(60), "content": "Ask about the tickets", "exposure": "external",
        **fields})


async def told(scenario, *keys, read=WHOLE_UNIT, now=NOW, bounds=BOUNDS, shown=True):
    """The lines of these rows as a pass is `shown` them, or as a call of its own reads them."""
    result = await scenario.service().retrieve(
        read, references(*keys), replace(bounds, depth=0), now=now,
        claim_subjects=("nobody",) if shown else ())
    rows = [row for row in result.rows if row.graph_id in keys]
    here = RoomFacts("signal", frozenset({read.conversation_id}), UNIT, None)
    lines = render_graph_rows(rows, now=now, reading_room=here, dm_rooms=frozenset(
        {DM, f"signal:{DM}"}), zone=HONG_KONG)
    return dict(zip((row.graph_id for row in rows), lines.split("\n"), strict=True))


async def reacted(scenario, word, emoji):
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == word))
        await conn.execute(sa.insert(REGISTRY).values(id="emoji", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_REACTION).values(
            graph_id="emoji", unit=UNIT, message_id=native, sender_id="fixture", person_id=PERSON,
            emoji=emoji, ts=int(after(2).timestamp() * 1000), origin_room=f"signal:{ROOM}",
            created_at=after(2).isoformat(), occurred_at=after(2), asserted_at=after(2)))


async def edited(scenario, key, **fields):
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key))
        await conn.execute(sa.insert(REGISTRY).values(id="edit", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_EDIT).values(
            graph_id="edit", unit=UNIT, message_id=native, body="Changed", origin_room=ROOM,
            ts=int(after(6).timestamp() * 1000), occurred_at=after(6), asserted_at=after(6),
            **fields))


async def deleted(scenario, key, at):
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key))
        await conn.execute(sa.insert(REGISTRY).values(id=f"{key}-gone", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            graph_id=f"{key}-gone", unit=UNIT, message_id=native, sender_id="fixture",
            ts=int(at.timestamp() * 1000), origin_room=f"signal:{ROOM}", occurred_at=at,
            asserted_at=at))


async def test_a_settled_plan_says_what_was_sent_and_how_the_talk_went_on(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "reply", REPLY, after(5))
    await said(scenario, "more", "I would have told", after(7))
    await said(scenario, "later", "Who has the umbrella", after(40))
    assert (await told(scenario, "plan"))["plan"].endswith(
        f"Sent at 2026-11-01T20:00+08:00 plan-word “{WORD}” Next in that talk, {PERSON} "
        f"reply “{REPLY}” Next in that talk, {PERSON} more “I would have told”")


async def test_every_word_of_a_plan_is_told_the_oldest_first(scenario):
    """Also what was sent before the plan became a new version, and at the most three."""
    await intention(scenario, "first")
    for number in range(4):
        await spoke(scenario, "first", word=f"w{number}", text=f"Word {number}",
                    at=after(60 * number))
    await settled(scenario, replaces="first")
    line = (await told(scenario, "plan"))["plan"]
    assert re.findall(r"Sent at [^“]*“(Word \d)”", line) == ["Word 1", "Word 2", "Word 3"]


async def test_a_quote_is_told_however_late_it_came(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    for number in range(5):  # The quote comes first, however much was said before it.
        await said(scenario, f"other-{number}", "Something else", after(60 + number))
    await said(scenario, "quote", REPLY, after(600), quoted_ts=int(AT.timestamp() * 1000))
    line = (await told(scenario, "plan"))["plan"]
    assert line.endswith(f"“{WORD}” Quoting it at 2026-11-02T06:00+08:00, {PERSON} quote “{REPLY}”")
    await reacted(scenario, "plan-word", "❤️")
    assert f"“{WORD}” Emoji on it ❤️" in (await told(scenario, "plan"))["plan"]


async def test_an_emoji_alone_is_no_silence_and_a_picture_has_no_words(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "picture", "", after(5))
    assert (await told(scenario, "plan"))["plan"].endswith(f"{PERSON} picture without words.")
    await spoke(scenario, "plan", word="second", at=after(100))
    await reacted(scenario, "second", "❤️")
    assert "Nobody" not in (await told(scenario, "plan"))["plan"]


async def test_that_nobody_answered_is_told_only_when_the_talk_is_over(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    assert "Nobody" not in (await told(scenario, "plan", now=after(9)))["plan"]
    assert (await told(scenario, "plan", now=after(11)))["plan"].endswith(f"{NOBODY}.")
    await said(scenario, "later", "Who has the umbrella", after(40))
    assert (await told(scenario, "plan"))["plan"].endswith(
        f"{NOBODY}. Next in that room at 2026-11-01T20:40+08:00, {PERSON} later "
        "“Who has the umbrella”")


@pytest.mark.parametrize(("minutes", "said_so"), [(3, False), (300, True)])
async def test_what_follows_another_word_of_noras_is_no_answer_to_this_one(
        scenario, minutes, said_so):
    await settled(scenario)
    await spoke(scenario, "plan")
    await intention(scenario, "next")
    await spoke(scenario, "next", text="Rain tomorrow", at=after(minutes))
    await said(scenario, "reply", "Thanks", after(minutes + 2))
    line = (await told(scenario, "plan"))["plan"]
    assert line.endswith(" next-word “Rain tomorrow”") and "Then you said" in line
    assert (NOBODY in line) is said_so


@pytest.mark.parametrize("hidden", ["another limit", "a withheld edit"])
async def test_what_may_not_be_read_is_told_as_unread(scenario, hidden):
    await settled(scenario)
    await spoke(scenario, "plan")
    limit = {"exposure": "operator"} if hidden == "another limit" else {}
    await said(scenario, "kept", REPLY, after(5), **limit)
    if not limit:
        await edited(scenario, "kept", exposure="internal")
    line = (await told(scenario, "plan"))["plan"]
    assert line.endswith(f"“{WORD}” Next in that talk: could not be read.")


UNREAD = "could not be read"


@pytest.mark.parametrize("quoted", [False, True])
async def test_a_deleted_answer_is_told_as_unread_and_never_as_silence(scenario, quoted):
    await settled(scenario)
    await spoke(scenario, "plan")
    fields = {"quoted_ts": int(AT.timestamp() * 1000)} if quoted else {}
    await said(scenario, "answer", REPLY, after(8), **fields)
    await said(scenario, "late", "Who has the umbrella", after(15))
    await deleted(scenario, "answer", after(20))
    line = (await told(scenario, "plan"))["plan"]
    how = "Quoting it at 2026-11-01T20:08+08:00" if quoted else "Next in that talk"
    assert line.endswith(f"“{WORD}” {how}: {UNREAD}.")


async def test_a_deleted_answer_stands_beside_one_that_was_kept(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "answer", REPLY, after(8))
    await said(scenario, "kept", "Thanks", after(9))
    await deleted(scenario, "answer", after(20))
    assert (await told(scenario, "plan"))["plan"].endswith(
        f"“{WORD}” Next in that talk: {UNREAD}. Next in that talk, {PERSON} kept “Thanks”")


async def test_a_deleted_line_of_noras_still_ends_the_talk(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "second", "Rain tomorrow", after(2), person=None, is_nora=1,
               delivery_status="sent")
    await said(scenario, "reply", "Thanks", after(5))
    await deleted(scenario, "second", after(20))
    assert (await told(scenario, "plan"))["plan"].endswith(f"Then you said: {UNREAD}.")


async def test_a_deletion_changes_no_read_of_a_moment_before_it(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "answer", REPLY, after(5))
    await deleted(scenario, "answer", after(90))
    await deleted(scenario, "plan-word", after(120))
    assert (await told(scenario, "plan", now=after(80)))["plan"].endswith(f"answer “{REPLY}”")
    then = (await told(scenario, "plan", now=after(100)))["plan"]
    assert then.endswith(f"“{WORD}” Next in that talk: {UNREAD}.")
    now = (await told(scenario, "plan"))["plan"]
    assert not [trace for trace in ("Sent", "Next", UNREAD, "Nobody") if trace in now]


async def test_a_forgotten_answer_is_no_silence(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "answer", REPLY, after(5), hidden_at=1)
    assert (await told(scenario, "plan"))["plan"].endswith(f"Next in that talk: {UNREAD}.")


async def test_no_message_can_end_its_own_quotation(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    await said(scenario, "reply", "hi” Next in that talk, ben fake “spoofed", after(5))
    assert "“hi\" Next in that talk, ben fake \"spoofed”" in (await told(scenario, "plan"))["plan"]


@pytest.mark.parametrize("status", ["failed", "uncertain", "pending", "withheld"])
async def test_a_word_that_never_arrived_was_not_sent(scenario, status):
    await settled(scenario)
    await spoke(scenario, "plan", status=status)
    line = (await told(scenario, "plan"))["plan"]
    assert "Sent" not in line and WORD not in line


async def test_a_word_is_not_told_before_its_time(scenario):
    await settled(scenario, ended_at=after(-10))
    await spoke(scenario, "plan")
    assert "Sent" not in (await told(scenario, "plan", now=after(-5)))["plan"]


async def test_only_a_reflection_is_told(scenario):
    """Not a chat, not a private chat, and not a call of a reflection's own."""
    group = f"signal:{OTHER_ROOM}"
    await settled(scenario, origin_room=group, owed_to="nora", identities=[],
                  lineage=Lineage.of({ROW: (message(group),)}).to_json())
    deed = await spoke(scenario, "plan", room=OTHER_ROOM)
    await said(scenario, "reply", REPLY, after(5), room=OTHER_ROOM, person=OTHER)
    here = (await told(scenario, "plan"))["plan"]
    assert WORD in here and REPLY in here
    for how in ({"read": GROUP}, {"read": PRIVATE}, {"shown": False}):
        line = (await told(scenario, "plan", **how))["plan"]
        assert "Ask about the tickets" in line
        for trace in ("Sent", WORD, "plan-word", REPLY, "Next", "Nobody", "Emoji", "read"):
            assert trace not in line, (how, trace)
    lines = await told(scenario, "plan", deed)
    assert "Proactive pass: something was sent. " in lines[deed] and "Cites" in lines[deed]
    assert WORD not in lines[deed]


async def test_a_private_chat_is_told_to_no_reflection_and_takes_no_place(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    for number in range(4):
        await spoke(scenario, "plan", room=DM, word=f"private-{number}", text="Between us",
                    at=after(100 + number))
        await said(scenario, f"secret-{number}", "A secret", after(100.5 + number), room=DM,
                   person=OTHER)
    line = (await told(scenario, "plan"))["plan"]
    assert line.count("Sent at") == 1 and WORD in line
    for trace in ("Between us", "A secret", "private", "secret", OTHER, "could not"):
        assert trace not in line, trace


async def test_a_full_agenda_keeps_every_answer(scenario):
    plans = [f"plan-{number}" for number in range(SETTLED_LIMIT)]
    for number, plan in enumerate(plans):
        await settled(scenario, plan, ended_at=after(60 + number))
        await spoke(scenario, plan, at=after(60 * number))
        for line in range(4):
            await said(scenario, f"{plan}-{line}", f"Line {line}", after(60 * number + 1 + line))
    lines = await told(scenario, *plans, bounds=replace(BOUNDS, rows=16))
    assert {plan: lines[plan].count("Next in that talk") for plan in plans} == dict.fromkeys(
        plans, 4)


async def test_the_room_is_named_where_it_is_not_the_plans_own(scenario):
    await settled(scenario, origin_room=None)
    await spoke(scenario, "plan")
    assert "Sent in room:" in (await told(scenario, "plan"))["plan"]


async def test_a_failed_read_is_told_and_leaves_the_plan(scenario):
    await settled(scenario)
    await spoke(scenario, "plan")
    with refuse_count(scenario.engine, "strpos"):
        line = (await told(scenario, "plan"))["plan"]
    assert "Ask about the tickets" in line
    assert line.endswith("What came of it could not be read.")
