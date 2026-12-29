"""What Nora means clearly is taken, though its form is another one; what is unclear or could tell
somebody what they may not know is refused as before."""

import re
from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY, GRAPH_EXCHANGE, INTENTION
from nora.infra.sql.item_registration import ItemPointers, RegistrationScope
from nora.memory import ActAuthority, ReadingRoom, act_pass
from nora.memory.app.act_scope import pass_shown
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.pass_inputs import WakeInput
from tests.infra.test_graph_propose import WAKE, surface
from tests.infra.test_item_registration import _UNIT, _registration, _Writer
from tests.infra.test_item_registration import engine as engine
from tests.infra.test_pass_anchors import NOW, SCOPE
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_retrieval_scope import (
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    SPOKEN,
    UNIT,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.test_room_tools import _call

WHOLE_UNIT = replace(SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
#: A reflection over the whole unit, as every call of 30 December was.
REFLECTION = replace(WAKE, room=None)
SAID, TALK, NOTE, LATER = "item:said", "aggregate:talk", "claim:note", "claim:later"
TABLET = "claim:tablet"
HERE = f"{UNIT}:identity:{PERSON}"
SURE = {"reasoning": "induced", "confidence": "medium"}
TOLD = {"reasoning": "told", "confidence": "high"}
REVIEW = "2099-12-01T18:00+08:00"
SATURDAY = {"kind": "time", "at": "2099-11-28T10:00+08:00", "zone": "Asia/Hong_Kong"}


def about(*targets, **how):
    return [{"target": target, **(how or SURE)} for target in targets]


def note(**changes):
    return {"op": "create_claim", "part": "trait", "title": "Friday dinners",
            "summary": "They eat out on Fridays.", "content": "They eat out most Fridays.",
            "citations": [TALK], "about": about(HERE), **SURE, **changes}


def plan(**changes):
    """Ben's plan: look on Tuesday whether anybody asked about Friday, and else ask."""
    return {"op": "open", "form": "achieve", "owner": "nora", "owed_to": "nora",
            "delivery": "when_it_comes_up", "review_time": REVIEW, "citations": [TALK],
            "content": "See on Tuesday whether anybody asked about Friday; if not, ask.",
            **changes}


def ask(**changes):
    return plan(**{"owed_to": PERSON, "delivery": "choose_moment", "trigger": SATURDAY,
                   "rooms": [f"signal:{ROOM}"], "content": "Ask on Saturday about the tablet.",
                   **changes})


@pytest.fixture
async def world(scenario):
    await scenario.item(SAID, "I am still at work on Fridays.")
    await scenario.exchange(TALK, "I am still at work on Fridays.")
    for id_ in (NOTE, LATER):
        await scenario.claim(id_, lineage=SPOKEN)
    await scenario.claim(TABLET, lineage=SPOKEN, part="situation")
    async with scenario.engine.begin() as conn:
        await RegistrationScope(scenario.policy, scenario.persons).write_about_in(conn, (
            ItemPointers(TALK, UNIT, (PERSON,), ROOM, NOW, NOW),))
    return scenario


def reflecting(*shown, context=REFLECTION):
    return act_pass(ActAuthority(UNIT, pass_context=context), shown=frozenset(shown))


async def send(world, name, *operations):
    [tool] = [tool for tool in surface(world).bind(WHOLE_UNIT, NOW, lambda: None)
              if tool.tool_name == name]
    return await _call(tool, operations=list(operations))


async def one(world, name, operation):
    [entry] = (await send(world, name, operation))["operations"]
    return entry


async def links(world, id_):
    async with world.engine.connect() as conn:
        return {(row.type, row.dst_id) for row in await conn.execute(sa.select(
            EDGE.c.type, EDGE.c.dst_id).where(EDGE.c.src_id == id_, EDGE.c.basis != "computed"))}


async def test_the_refused_operations_of_30_december_again(world):
    """All but one sent as broken text, by the number of their call. `{unit}` is what the prompt
    names the unit by."""
    of_the_unit = {"about": about(HERE, "{unit}")}
    refused = (
        *((call, "graph_propose", note(**of_the_unit), "admitted")
          for call in (0, 0, 3, 7, 10, 13, 13, 18, 23, 25, 25, 28, 28)),
        (6, "graph_commit", ask(about=about(HERE, **TOLD), rests_on=[NOTE]), "admitted"),
        (7, "graph_propose", {**note(part="situation", **TOLD), "op": "revise", "base": TABLET},
         "admitted"),
        (21, "graph_propose", note(**TOLD, about=about("{unit}", **TOLD)), "admitted"),
        (25, "graph_propose", note(part="situation", sort="ongoing", **TOLD,
                                   about=about(HERE, "{unit}", **TOLD)), "admitted"),
        (9, "graph_commit", ask(citations=[NOTE, SAID]), "admitted"),
        (17, "graph_commit", ask(citations=[SAID, NOTE], rests_on=[NOTE]), "admitted"),
        (12, "graph_propose", {"op": "retire", "base": NOTE, "citations": [NOTE], **SURE},
         "admitted"),
        (22, "graph_commit", plan(rests_on=[LATER]), "admitted"),
        (27, "graph_commit", ask(citations=[SAID, "26"]), "citation_not_shown"),
        (5, "graph_propose", {"op": "retire", "base": NOTE, "citations": [TALK], **SURE},
         "stale_base"),
        (5, "graph_propose", {"op": "retire", "base": LATER, "confirmed_by": LATER,
                              "citations": [TALK], **SURE}, "illegal_transition"),
    )
    with reflecting(SAID, TALK, NOTE, LATER, TABLET):
        assembled = await _assembler(world).assemble(
            "wake", WakeInput((GraphStimulus(UNIT, "new_item", SAID, NOW, "messages", ROOM),)),
            (), WHOLE_UNIT, NOW)
        pass_shown().update(assembled.shown)
        prompt = "".join(block.render() for block in assembled.blocks)
        [unit] = re.findall(r'subject_id="([^"]+)" kind="unit"', prompt)

        def named(value):
            return [{**link, "target": link["target"].replace("{unit}", unit)} for link in value]

        came = []
        for call, name, raw, _ in refused:
            entry = await one(world, name, {**raw, **(
                {"about": named(raw["about"])} if "about" in raw else {})})
            came.append((call, entry.get("reason", entry["status"])))
        # Call 31 said again that it goes to no other room.
        opened = await one(world, "graph_commit", ask(trigger={**SATURDAY, "at": REVIEW}))
        again = {**ask(trigger={**SATURDAY, "at": REVIEW}), "op": "revise", "base": opened["id"]}
        came.append((31, (await one(world, "graph_commit", {**again, "rooms": []}))["status"]))
    assert came == [*((call, outcome) for call, _, _, outcome in refused), (31, "admitted")]


async def test_a_row_named_under_the_wrong_link_is_kept_under_its_own(world):
    with reflecting(SAID, TALK, NOTE, LATER, HERE):
        intended = await one(world, "graph_commit", plan(
            citations=[NOTE], rests_on=[SAID], about=about(TALK, LATER)))
        noted = await one(world, "graph_propose", note(
            citations=[SAID, NOTE], about=about(HERE, TALK, LATER)))
    assert intended["status"] == noted["status"] == "admitted", (intended, noted)
    assert await links(world, intended["id"]) == {
        ("cites", SAID), ("cites", TALK), ("rests_on", NOTE), ("rests_on", LATER)}
    assert await links(world, noted["id"]) == {
        ("about", HERE), ("cites", SAID), ("cites", TALK), ("draws_on", NOTE),
        ("draws_on", LATER)}
    assert intended["note"].count("kept as what it rests on") == 2
    assert noted["note"].count("kept as what it draws on") == 2
    assert intended["note"].count("kept as a citation") == 2


async def test_a_plan_of_her_own_ends_when_sent_and_comes_back_at_its_review(world):
    with reflecting(TALK):
        opened = await one(world, "graph_commit", plan())
        assert opened["status"] == "admitted", opened
        assert "You look at it again on Tuesday 2099-12-01 at 18:00" in opened["note"]
        spoken = await one(world, "graph_commit", {
            **plan(delivery="choose_moment", trigger=SATURDAY), "op": "revise",
            "base": opened["id"]})
        assert spoken["status"] == "admitted", spoken
        no_day = await one(world, "graph_commit", {
            key: value for key, value in plan().items() if key != "review_time"})
        theirs = await one(world, "graph_commit", plan(owner=PERSON))
    assert [entry["field"] for entry in (no_day, theirs)] == ["condition", "condition"]
    async with world.engine.connect() as conn:
        held = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id.in_((opened["id"], spoken["id"]))))).all()
    assert [(row.done_when_form, row.done_when, row.deadline) for row in held] == [
        ("act_event", {"own_delivery": True}, None)] * 2


async def test_in_a_chat_a_reminder_without_a_time_is_still_asked_for(world):
    called = replace(REFLECTION, occasion="called", writer="engagement")
    refused = parse_intention_operation(plan(), called)
    assert (refused.reason, refused.field) == ("invalid_field", "condition")


async def test_what_is_unclear_or_rests_on_nothing_stays_refused(world):
    await world.exchange("aggregate:own", "I will ask.")
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "aggregate:own").values(identities=[]))
    cases = {
        "a note made of notes alone": (note(citations=[NOTE]), "unrooted_citation"),
        "a lesson that counts a note": (note(part="lesson", citations=[SAID, NOTE]),
                                        "unrooted_citation"),
        "somebody nobody showed": (note(about=about(HERE, f"{UNIT}:identity:{OTHER}")),
                                   "illegal_endpoints"),
        "a note nobody showed": (note(citations=[SAID, LATER]), "citation_not_shown"),
        "told by nobody but herself": (
            note(citations=["aggregate:own"], about=about(HERE, **TOLD), **TOLD),
            "told_without_identity"),
    }
    with reflecting(SAID, TALK, NOTE, HERE, "aggregate:own"):
        came = {name: (await one(world, "graph_propose", raw)).get("reason")
                for name, (raw, _) in cases.items()}
    assert came == {name: reason for name, (_, reason) in cases.items()}


async def test_a_note_named_as_a_source_brings_its_limits_along(world):
    private, elsewhere = "claim:private", "claim:elsewhere"
    await world.item("item:private", room=DM, dm=True, person=OTHER)
    await world.inferred_claim(private, "item:private")
    await world.claim(elsewhere, origin_room=OTHER_ROOM, exposure="internal", lineage=Lineage.of(
        {ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json())
    with reflecting(SAID, private, elsewhere):
        sent = await one(world, "graph_commit", ask(citations=[SAID, private]))
        kept = await one(world, "graph_commit", plan(citations=[SAID, elsewhere]))
    assert sent["reason"] == "scope_widening", sent
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id == kept["id"]))).one()
    assert (row.origin_room, row.exposure) == (None, "internal")
    assert OTHER_ROOM in str(row.lineage) and ROOM in str(row.lineage)


async def test_the_first_message_of_a_unit_brings_the_units_own_row(engine):
    await _Writer(engine, _registration())._message_event("messages")
    async with engine.connect() as conn:
        [row] = (await conn.execute(sa.select(ENTITY).where(
            ENTITY.c.pointer_kind == "unit"))).all()
    assert (row.id, row.unit, row.state) == (f"{_UNIT}:unit:{_UNIT}", _UNIT, "admitted")
