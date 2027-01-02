"""What Nora means clearly is taken, though its form is another one; what is unclear or could tell
somebody what they may not know is refused as before."""

import asyncio
import re
from dataclasses import replace
from datetime import datetime
from itertools import product
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.domain.graph_registration import EXPOSURE_ORDER
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage, message, said
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.item_registration import ItemPointers, RegistrationScope
from nora.infra.sql.rollups import SqlRollupStore
from nora.memory import ActAuthority, ReadingRoom, act_pass
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.adapters.verify import SqlIntentionVerification
from nora.memory.app.act_scope import graph_handles, pass_shown
from nora.memory.app.verify import IntentionVerifier
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.pass_inputs import WakeInput
from nora.obs.metrics import Metrics
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_graph_propose import WAKE, surface
from tests.infra.test_item_registration import _PERSON, _UNIT, _registration, _Writer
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
from tests.infra.test_room_busy import service, slots
from tests.test_room_tools import _call

WHOLE_UNIT = replace(SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
#: A reflection over the whole unit, as every call of 30 December was.
REFLECTION = replace(WAKE, room=None)
CHAT = replace(REFLECTION, occasion="called", writer="engagement", room=f"signal:{ROOM}")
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
        talked = await one(world, "graph_commit", plan(citations=[], rests_on=[TALK]))
        intended = await one(world, "graph_commit", plan(
            citations=[NOTE], rests_on=[SAID], about=about(HERE, TALK, LATER)))
        noted = await one(world, "graph_propose", note(
            citations=[SAID, NOTE], about=about(HERE, TALK, LATER)))
    assert intended["status"] == noted["status"] == "admitted", (intended, noted)
    assert await links(world, intended["id"]) == {
        ("about", HERE), ("cites", SAID), ("cites", TALK), ("rests_on", NOTE),
        ("rests_on", LATER)}
    assert await links(world, noted["id"]) == {
        ("about", HERE), ("cites", SAID), ("cites", TALK), ("draws_on", NOTE),
        ("draws_on", LATER)}
    assert await links(world, talked["id"]) == {("cites", TALK)}
    assert intended["note"].count("kept as what it rests on") == 2
    assert noted["note"].count("kept as what it draws on") == 2
    assert intended["note"].count("kept as a citation") == 2


async def test_a_plan_of_her_own_ends_when_sent_and_comes_back_at_its_review(world):
    with reflecting(TALK):
        opened = await one(world, "graph_commit", plan())
        assert opened["status"] == "admitted", opened
        assert "deadline was set to Tuesday 2099-12-08 at 18:00, for it to end" in opened["note"]
        later = await one(world, "graph_commit", {
            **plan(review_time="2099-12-03T18:00+08:00"), "op": "revise", "base": opened["id"]})
        undated = plan(content="Ask about Friday, whoever is there.")
        del undated["review_time"]
        undated = await one(world, "graph_commit", {
            **undated, "op": "revise", "base": later["id"]})
        assert "deadline was set to Thursday 2099-12-10 at 18:00" in undated["note"]
        spoken = await one(world, "graph_commit", {
            **plan(delivery="choose_moment", trigger=SATURDAY), "op": "revise",
            "base": undated["id"]})
        assert spoken["status"] == "admitted", spoken
        no_day = await one(world, "graph_commit", {
            key: value for key, value in plan().items() if key != "review_time"})
        theirs = await one(world, "graph_commit", plan(owner=PERSON))
    assert [entry["field"] for entry in (no_day, theirs)] == ["condition", "condition"]
    async with world.engine.connect() as conn:
        held = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id.in_((opened["id"], undated["id"], spoken["id"]))).order_by(
            INTENTION.c.deadline))).all()
    assert [(row.done_when, row.deadline and f"{row.deadline:%m-%d %H}") for row in held] == [
        ({"own_delivery": True}, ends) for ends in ("12-08 10", "12-10 10", None)]


async def test_in_a_chat_a_reminder_without_a_time_is_still_asked_for(world):
    called = replace(REFLECTION, occasion="called", writer="engagement")
    refused = parse_intention_operation(plan(), called, zone=HONG_KONG)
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
    async with engine.begin() as conn:  # And so does an item that names nobody and no room.
        await _registration().scope.write_about_in(conn, (
            ItemPointers("item:bare", "bare-unit", (), None, NOW, NOW),))
    async with engine.connect() as conn:
        [bare, row] = (await conn.execute(sa.select(ENTITY).where(
            ENTITY.c.pointer_kind == "unit").order_by(ENTITY.c.id))).all()
    assert (bare.id, bare.state) == ("bare-unit:unit:bare-unit", "admitted")
    assert (row.id, row.unit, row.state) == (f"{_UNIT}:unit:{_UNIT}", _UNIT, "admitted")


async def _row(world, id_):
    """What says who may be told of a row: whom it is about, its limits and its room."""
    async with world.engine.connect() as conn:
        for table in (CLAIM, INTENTION):
            if row := (await conn.execute(sa.select(table).where(table.c.id == id_))).one_or_none():
                about = set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
                    EDGE.c.src_id == id_, EDGE.c.type == "about", EDGE.c.state == "live")))
                limits = {*Lineage.from_json(row.lineage).entries()}
                # What is not known to be words is told to fewer than what is.
                limits |= {said(one.origin) for one in limits if one == message(one.origin)}
                return (about | {f"{UNIT}:identity:{one}" for one in row.identities},
                        limits | {
                            *EXPOSURE_ORDER[:EXPOSURE_ORDER.index(row.exposure) + 1]},
                        row.origin_room)


@pytest.mark.parametrize("name", ["graph_propose", "graph_commit"])
@pytest.mark.parametrize("revised", [False, True])
async def test_what_code_puts_right_never_has_fewer_people_or_more_readers(world, name, revised):
    """Every place a row can be named in, with every kind of row, beside the call written right by
    hand and the version before."""
    there, lesson = f"{UNIT}:identity:{OTHER}", "claim:lesson"
    await world.exchange("aggregate:there", room=OTHER_ROOM, person=OTHER, exposure="internal")
    await world.claim(lesson, part="lesson", lineage=SPOKEN)
    async with world.engine.begin() as conn:
        await RegistrationScope(world.policy, world.persons).write_about_in(conn, (
            ItemPointers("aggregate:there", UNIT, (OTHER,), OTHER_ROOM, NOW, NOW),))
    write, seen = note if name == "graph_propose" else plan, dict[tuple, str]()
    kinds = {SAID: "message", TALK: "talk", "aggregate:there": "talk elsewhere", NOTE: "note",
             lesson: "lesson"}
    places = {  # Where the row is named, and the same call with it named there by nobody.
        "about alone": lambda ref: ({"about": about(ref)}, {}),
        "about beside the person": lambda ref: (
            {"about": about(HERE, ref)}, {"about": about(HERE)}),
        "about beside another": lambda ref: ({"about": about(there, ref)}, {"about": about(there)}),
        "cited": lambda ref: ({"citations": [SAID, ref]}, {}),
        **({"rests on": lambda ref: ({"rests_on": [ref]}, {})} if name == "graph_commit" else {}),
    }
    with reflecting(SAID, TALK, "aggregate:there", NOTE, lesson, HERE, there):
        for place, ref in product(places, kinds):
            async def written(ref=ref, **fields):
                before = await one(world, name, write(about=about(HERE), citations=[SAID]))
                raw = {key: value for key, value in write(citations=[SAID]).items()
                       if key != "about"} | fields
                entry = await one(world, name, raw if not revised else {
                    **raw, "op": "revise", "base": before["id"]})
                return entry, await _row(world, before["id"]) if revised else (set(), set(), None)

            asked, by_hand = places[place](ref)
            entry, before = await written(**asked)
            seen[place, kinds[ref]] = entry["status"]
            if entry["status"] != "admitted":
                continue
            if not ref.startswith("claim:"):
                by_hand["citations"] = [SAID, ref]
            elif name == "graph_commit":
                by_hand["rests_on"] = [ref]
            corrected, _ = await written(**by_hand)
            assert corrected["status"] == "admitted", (place, ref, corrected)
            people, limits, room = await _row(world, entry["id"])
            for other_people, other_limits, other_room in (
                before, await _row(world, corrected["id"])):
                assert people >= other_people, (place, ref)
                assert limits >= other_limits, (place, ref)
                assert room in (None, other_room) or other_room is None, (place, ref)
    refused = {place for (place, _), status in seen.items() if status != "admitted"}
    # A revision that names somebody takes the others off; a new row must name somebody.
    assert refused == ({"about beside the person", "about beside another"} if revised
                       else {"about alone"})


async def test_a_lesson_is_not_put_right(world):
    await world.claim("claim:lesson", part="lesson", lineage=SPOKEN)
    with reflecting(SAID, "claim:lesson"):
        [entry] = (await send(world, "graph_propose", {
            "op": "retire", "base": "claim:lesson", "citations": ["claim:lesson"], **SURE},
        ))["operations"]
    assert entry["reason"] == "unrooted_citation"


async def test_a_plan_nobody_moves_ends_and_closing_it_again_is_no_refusal(world):
    with reflecting(SAID):
        opened = await one(world, "graph_commit", plan(citations=[SAID]))
    after = datetime.fromisoformat("2099-12-08T18:01+08:00")
    await IntentionVerifier(
        SqlIntentionVerification(world.engine, world.graph), SqlRollupStore(world.engine),
        lambda: after, max_poll_gap_ms=900_000, room_slots=FakeRoomSlots({}),
    ).run_once()
    metrics = Metrics()
    with reflecting(SAID, opened["id"]):
        [again] = (await service(world, slots(world), metrics=metrics).admit((
            parse_intention_operation({
                "op": "close", "base": opened["id"], "closing_evidence": SAID}, REFLECTION,
                zone=HONG_KONG),
        ), REFLECTION, (SAID, opened["id"]))).outcomes
    assert again.reason == "not_open"
    assert metrics.get("nora_cognition_admission_total",
                       kind="close_intention", outcome="unneeded") == 1
    assert not metrics.get("nora_cognition_refused_total", verb="close_intention", rule="not_open")


@pytest.mark.parametrize(("owed_to", "ends"), [("nora", True), (PERSON, False)])
async def test_in_a_chat_only_her_own_plan_is_given_an_end(world, owed_to, ends):
    asked = parse_intention_operation(plan(owed_to=owed_to, citations=[SAID], condition={
        "form": "act_event", "value": {"own_delivery": True}}), CHAT, zone=HONG_KONG)
    [stored] = (await service(world, slots(world)).admit((asked,), CHAT, (SAID,))).outcomes
    async with world.engine.connect() as conn:
        [deadline] = await conn.scalars(sa.select(INTENTION.c.deadline).where(
            INTENTION.c.id == stored.id))
    assert (deadline is not None, bool(stored.put_right)) == (ends, ends)


@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("owed_to", ["nora", PERSON])
async def test_a_plan_keeps_its_end_however_it_is_revised(world, chat, owed_to):
    dates = {  # The review is on 1 December, so code let it end on the 8th.
        "none": ({}, "12-08"),
        "an earlier review": ({"review_time": "2099-11-25T18:00+08:00"}, "12-08"),
        "a later review": ({"review_time": "2099-12-20T18:00+08:00"}, "12-27"),
        "a deadline": ({"deadline": "2099-12-24T18:00+08:00"}, "12-24"),
    }
    ends = {}
    for name, (given, _) in dates.items():
        with reflecting(SAID):
            opened = await one(world, "graph_commit", plan(owed_to=owed_to, citations=[SAID]))
        again = {key: value for key, value in plan(owed_to=owed_to, citations=[SAID]).items()
                 if key != "review_time"} | given | {"op": "revise", "base": opened["id"]}
        if chat:
            with reflecting(SAID, opened["id"], context=CHAT) as active:
                [entry] = (await _chat_tool(world)([again]))["operations"]
                assert "deadline" not in active.handles  # The word names no row.
        else:
            with reflecting(SAID, opened["id"]):
                entry = await one(world, "graph_commit", again)
        assert entry["status"] == "admitted", (name, entry)
        ends[name] = await _end(world, entry["id"])
    assert ends == {name: end for name, (_, end) in dates.items()}


async def test_nora_is_known_by_her_handle_when_a_plan_is_given_an_end(world):
    herself = f"{UNIT}:nora:nora"
    await world.entity(herself, pointer_kind="nora", pointer_ref="nora")
    with reflecting(SAID, herself, context=CHAT):
        handle = graph_handles({herself})[herself]
        assert handle != "nora"
        [entry] = (await _chat_tool(world)([plan(owed_to=handle, citations=[SAID], condition={
            "form": "act_event", "value": {"own_delivery": True}})]))["operations"]
    assert await _end(world, entry["id"]) == "12-08"


@pytest.mark.parametrize(("name", "operation"), [
    ("graph_commit", plan(citations=[SAID])),
    ("graph_commit", ask(rests_on=[SAID])),
    ("graph_propose", note(citations=[TALK, NOTE])),
], ids=["a deadline", "a row of a plan", "a row of a note"])
async def test_a_call_is_counted_as_its_tool_whatever_was_put_right(
        world, name, operation):
    tools = surface(world)
    [tool] = [one for one in tools.bind(WHOLE_UNIT, NOW, lambda: None) if one.tool_name == name]
    with reflecting(HERE, SAID, TALK, NOTE):
        [entry] = (await _call(tool, operations=[operation]))["operations"]
    assert entry["status"] == "admitted" and " was " in entry["note"], entry
    counted = {dict(labels)["tool"] for series, labels in tools._metrics.snapshot()
               if series == "nora_tool_calls_total"}
    assert counted == {name}


async def _end(world, id_):
    async with world.engine.connect() as conn:
        at = await conn.scalar(sa.select(INTENTION.c.deadline).where(INTENTION.c.id == id_))
    return at and f"{at:%m-%d}"


def _chat_tool(world):
    return _make_graph_commit(SimpleNamespace(
        intention_admission=service(world, slots(world)), metrics=Metrics()))


async def test_a_talk_of_somebody_nobody_knows_any_more_is_not_told(world):
    await world.exchange("aggregate:gone", person="gone")
    with reflecting(HERE, "aggregate:gone"):
        entry = await one(world, "graph_propose", note(
            citations=["aggregate:gone"], about=about(HERE, **TOLD), **TOLD))
    assert entry["reason"] == "told_without_identity"


async def test_no_rooms_is_passed_over_only_in_a_revision():
    refused = [parse_intention_operation(raw, REFLECTION, zone=HONG_KONG) for raw in (
        ask(rooms=[]), {"op": "drop", "base": "intention:one", "rooms": []})]
    assert [(entry.reason, entry.field) for entry in refused] == [("invalid_field", "rooms")] * 2


async def test_the_first_items_of_a_unit_never_lock_each_other_out(engine):
    """One transaction with an item of each of two people, beside one with an item of the second:
    the second waits for the unit's own row, which only the first has written yet."""
    scope, second = _registration(also=("other",)).scope, asyncio.Future()
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values([
            {"id": f"item:{one}", "unit": _UNIT, "kind": "item"} for one in "abc"]))

    async def write(conn, key, person):
        await scope.write_about_in(conn, (ItemPointers(key, _UNIT, (person,), None, NOW, NOW),))

    async def beside():
        async with engine.begin() as conn:
            second.set_result(await conn.scalar(sa.text("SELECT pg_backend_pid()")))
            await write(conn, "item:c", "other")

    async with (asyncio.timeout(30), asyncio.TaskGroup() as both, engine.begin() as conn,
                engine.connect() as watch):
        await write(conn, "item:a", _PERSON)
        both.create_task(beside())
        await until_waiting(watch, await second)
        await write(conn, "item:b", "other")


async def until_waiting(conn, pid):
    waits = sa.text("SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = :pid")
    while not await conn.scalar(waits, {"pid": pid}):
        await conn.rollback()
        await asyncio.sleep(0.01)
