"""A text of Nora's that did not go out may be said by a later pass only where nothing barred stands
in it, to the people who heard its room when it was written. The examples are invented."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from nora.agent.egress import (
    barred_parts,
    holds_nothing_barred,
    kept_from,
    scan_outside,
)
from nora.agent.pass_tools import PassToolRecorder
from nora.agent.room import Room
from nora.agent.tool_deps import ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.domain.lineage import LiveRoom, RenderRoom, RoomFacts
from nora.memory import ActEnvelope, act_event, record_pass_expression
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.adapters.retrieval_load import _content
from nora.memory.adapters.retrieval_scope import heard_by
from nora.memory.app.act_scope import record_pass_tool, remember_heard_by, remember_own_note
from nora.persons import Persons
from tests.unit.test_engagement_egress import PRIVATE, _authority, _delivery
from tests.unit.test_graph_row_render import DM, DM_ROOMS, ITEM, NOW, RENDER

DRAFT = "Shall we ask the harbour office whether the ferry still sails on the first of March?"
HERE = RoomFacts("signal", frozenset({"room"}), "unit", frozenset({"ana", "ben"}))
ROOM_KEY = "signal:room"
PEOPLE = "1f" * 8


class Kept:
    """What a pass leaves in the store, by kind."""

    def __init__(self):
        self.rows = []

    async def append_pass(self, authority, kind, content, **_):
        self.rows.append({"output_kind": kind, "content": content})


async def left_by(*, wrote=None, sends=None, status="held_for_review", people=PEOPLE,
                  shown=(), tools=(), check=holds_nothing_barred):
    """The row that one pass keeps of a text it wrote or tried to send, after it was `shown` rows
    and used `tools`."""
    store = Kept()
    with act_event("pass-1", _authority("proactive"), ActEnvelope(store)):
        if people is not None:
            remember_heard_by(ROOM_KEY, people)
        for row, reading in shown:
            render_graph_row(row, **reading)
        for name in tools:
            PassToolRecorder()._before_pass_tool(SimpleNamespace(
                tool_use={"name": name, "toolUseId": name, "input": {}}))
        if wrote is not None:
            await record_pass_expression([{"role": "assistant", "content": [{"text": wrote}]}],
                                         clean=check)
        if sends is not None:
            use = {"name": "message_send", "toolUseId": "send", "input": sends}
            await record_pass_tool(use, status, [{"text": json.dumps({"status": status})}],
                                   clean=check)
    [row] = store.rows
    return row


def as_read(row, **changes):
    content = _content("nora_pass_output", row, NOW, 4096)
    return replace(ITEM, source="nora_pass_output", content=content, exposure="internal",
                   identities=(), **changes)


async def said_later(kept, text=DRAFT, *, people=PEOPLE, also=(), room=ROOM_KEY, **changes):
    """Whether a later pass that is shown the kept row may say `text`."""
    delivery, sink, _ = _delivery()
    with act_event("pass-2", _authority("proactive")):
        if people is not None:
            remember_heard_by(room, people)
        render_graph_row(as_read(kept, **changes), **RENDER)
        for row in also:
            render_graph_row(row, **RENDER)
        went = await delivery.deliver(text)
    assert bool(sink.sent) is went
    return went


BARRED = f"{DRAFT} {PRIVATE}"
ELSEWHERE = replace(ITEM, content=PRIVATE, exposure="external", origin_room="dm",
                    room_id="signal:dm")
PLACE = replace(ITEM, content=PRIVATE, exposure="location")
NOTE = replace(ITEM, source="graph_deed", exposure="internal", content={
    "text": "Proactive pass.", "handoff_note": {"text": PRIVATE, "do_not_share": True}})
LOCATED = {**RENDER, "reading_room": replace(HERE, location=True)}


@pytest.mark.parametrize("shown", [
    pytest.param((replace(ITEM, content=PRIVATE), RENDER), id="an internal row"),
    pytest.param((replace(ITEM, kind="intention", state="open", content=PRIVATE), RENDER),
                 id="a plan with another room's words"),
    pytest.param((ELSEWHERE, RENDER), id="another private chat"),
    pytest.param((NOTE, RENDER), id="a handoff note"),
    pytest.param((PLACE, LOCATED), id="a place told where location is on"),
    pytest.param((ELSEWHERE, {**RENDER, "reading_room": DM}), id="this private chat"),
])
@pytest.mark.parametrize("how", ["wrote", "sends"])
async def test_a_draft_that_repeats_what_its_pass_was_to_keep_stays_barred(shown, how):
    words = {"wrote": BARRED} if how == "wrote" else {"sends": {"text": BARRED}}
    kept = await left_by(**words, shown=[shown])
    assert not await said_later(kept)
    assert not await said_later(kept, PRIVATE)


@pytest.mark.parametrize("tool", ["location_read", "location_query", "routine_read",
                                  "activity_read"])
async def test_a_draft_stays_barred_after_a_tool_told_of_a_person(tool):
    """No row shows such an answer, so nothing can tell whether the draft repeats it."""
    assert not await said_later(await left_by(wrote=DRAFT, tools=[tool]))
    assert await said_later(await left_by(wrote=DRAFT, tools=["web_search", "graph_search"]))


def _breaks(_draft):
    raise RuntimeError("no answer")


@pytest.mark.parametrize("kept", [
    pytest.param({"people": None}, id="nobody asked who was there"),
    pytest.param({"people": ""}, id="somebody there was unknown"),
    pytest.param({"check": _breaks}, id="the check failed"),
])
async def test_a_draft_that_could_not_be_checked_stays_barred(kept):
    assert not await said_later(await left_by(wrote=DRAFT, **kept))


@pytest.mark.parametrize("old", [
    {"output_kind": "expression", "content": [DRAFT]},
    {"output_kind": "tool_call", "content": [json.dumps(
        {"tool": "message_send", "arguments": {"text": DRAFT}, "status": "refused"})]},
])
async def test_a_text_kept_without_the_check_stays_barred(old):
    assert not await said_later(old)


@pytest.mark.parametrize("later", [
    pytest.param({"people": "2e" * 8}, id="other people"),
    pytest.param({"people": ""}, id="somebody unknown came"),
    pytest.param({"people": None}, id="nobody asked"),
    pytest.param({"room": "signal:other"}, id="the pass is another room's"),
    pytest.param({"origin_room": "other", "room_id": "signal:other"}, id="another room's draft"),
    pytest.param({"origin_room": "dm", "room_id": "signal:dm"}, id="a private chat's draft"),
    pytest.param({"origin_room": None, "room_id": None}, id="a draft of no room"),
])
async def test_a_checked_draft_is_said_only_in_its_room_to_the_same_people(later):
    kept = await left_by(wrote=DRAFT)
    assert await said_later(kept)
    assert not await said_later(kept, **later)


@pytest.mark.parametrize("row", [
    {"name": "web_fetch", "input": {"text": DRAFT}, "status": "unavailable"},
    {"name": "message_send", "input": {"text": DRAFT, "room": "other"}, "status": "refused"},
    {"name": "message_send", "input": {"text": DRAFT}, "status": "ok"},
], ids=["another tool", "a relay", "a message that went out"])
async def test_only_a_message_for_this_room_that_did_not_go_out_is_a_draft(row):
    store = Kept()
    with act_event("pass-1", _authority("called"), ActEnvelope(store)):
        remember_heard_by(ROOM_KEY, PEOPLE)
        await record_pass_tool(
            {"name": row["name"], "toolUseId": "1", "input": row["input"]}, row["status"],
            [{"text": DRAFT}], clean=holds_nothing_barred)
    [kept] = store.rows
    assert not await said_later(kept)


async def test_a_later_plan_with_the_words_of_a_checked_draft_still_bars_them():
    plan = replace(ITEM, kind="intention", state="open", content=DRAFT)
    assert not await said_later(await left_by(wrote=DRAFT), also=[plan])


async def test_a_checked_draft_goes_to_no_other_room_and_no_service():
    kept = await left_by(wrote=DRAFT)
    with act_event("pass-2", _authority("called")):
        remember_heard_by(ROOM_KEY, PEOPLE)
        render_graph_row(as_read(kept), **RENDER)
        for location in (False, True):
            assert kept_from(DRAFT, location=location, asked="") == "internal_exposure"
        assert scan_outside(DRAFT, content_checks=False) == "internal_exposure"


@pytest.mark.parametrize("how", ["wrote", "held", "refused"])
async def test_a_checked_draft_may_be_said_by_a_later_pass_in_its_room(how):
    kept = (await left_by(wrote=DRAFT) if how == "wrote" else await left_by(
        sends={"text": DRAFT}, status="held_for_review" if how == "held" else "refused"))
    line = render_graph_row(as_read(kept), **RENDER)
    assert DRAFT in line and PEOPLE not in line
    assert "Do not share." in line, "outside its own pass nobody is known to hear it"
    assert await said_later(kept)
    assert await said_later(kept, f"{DRAFT} It is urgent.")


async def test_a_draft_that_repeats_a_checked_draft_is_judged_by_its_own_words():
    first = await left_by(wrote=DRAFT)
    earlier = (as_read(first), RENDER)
    assert await said_later(await left_by(wrote=f"{DRAFT} Or not?", shown=[earlier]))
    assert not await said_later(await left_by(wrote=BARRED, shown=[
        earlier, (replace(ITEM, content=PRIVATE), RENDER)]))


@pytest.mark.parametrize(("changes", "live"), [
    ({"persons": None}, None), ({"unnamed": True}, None),
    ({}, LiveRoom(frozenset({"ana", "ben"}), unnamed=1)),
    ({}, LiveRoom(frozenset({"ana", "ben"}), available=False)),
    ({}, LiveRoom(frozenset({"ana", "ben"}), degraded=True)),
])
def test_who_hears_a_room_is_unknown_unless_everybody_there_is_known(changes, live):
    known = LiveRoom(frozenset({"ana", "ben"}))
    room = RenderRoom(replace(HERE, **changes), live=live or known)
    assert heard_by(room, ROOM_KEY) == ""
    assert heard_by(RenderRoom(HERE), ROOM_KEY) == "", "nobody looked who is there"


def test_who_hears_a_room_changes_with_its_people_and_with_who_shares_a_place():
    live = LiveRoom(frozenset({"ana", "ben"}))
    room = RenderRoom(HERE, live=live)
    same = RenderRoom(replace(HERE, persons=frozenset({"ben", "ana"})), live=live)
    assert heard_by(room, ROOM_KEY) == heard_by(same, ROOM_KEY) != ""
    others = [
        replace(room, live=LiveRoom(frozenset({"ana", "ben", "carl"}))),
        replace(room, room=replace(HERE, location=True)),
        replace(room, circles=(frozenset({"ana", "ben"}),)),
    ]
    assert len({heard_by(room, ROOM_KEY), heard_by(room, "signal:other"),
                *(heard_by(other, ROOM_KEY) for other in others)}) == 5


def test_people_who_change_during_a_pass_are_no_longer_known():
    with act_event("pass-1", _authority("called")) as active:
        remember_heard_by(ROOM_KEY, PEOPLE)
        remember_heard_by("signal:other", "2e" * 8)
        assert active.heard_by == PEOPLE
        remember_heard_by(ROOM_KEY, "2e" * 8)
        remember_heard_by(ROOM_KEY, PEOPLE)
        assert active.heard_by == ""


def _send(delivery):
    people = Persons(by_person={}, index={})
    room = Room(platform="signal", conversation_id="room", roster_source=None, persons=people)
    return next(tool.call for tool in build_tool_specs(deps=ToolDeps(turn=TurnDeps(
        store=None, conversation_id="room", conversation_type="group", persons=people,
        deliverer=delivery, metrics=delivery._metrics, room=room,
    ))) if tool.name == "message_send")


PLAN = replace(ITEM, kind="intention", state="open", content=f"Tell them: {PRIVATE}")
OWN = replace(ITEM, source="nora_pass_output",
              content={"output_kind": "expression", "content": [PRIVATE]})
SENT = replace(ITEM, source="nora_pass_output", content={
    "output_kind": "tool_call", "content": [json.dumps(
        {"tool": "message_send", "arguments": {"text": PRIVATE}})]})
LOOK = replace(ITEM, source="nora_pass_output", content={
    "output_kind": "tool_call", "content": [json.dumps({"tool": "web_fetch", "result": PRIVATE})]})


@pytest.mark.parametrize(("row", "told"), [
    (PLAN, "your own plan"), (OWN, "an earlier text of yours"), (SENT, "an earlier text of yours"),
    (NOTE, "kept of an earlier pass"), (LOOK, "kept of an earlier pass"),
    (ELSEWHERE, "something you may not tell here"),
])
async def test_a_refusal_says_what_was_hit_and_which_words_of_the_message(row, told):
    delivery, _, _ = _delivery()
    with act_event("pass-2", _authority("called")):
        render_graph_row(row, **RENDER)
        answer = await _send(delivery)(text=f"The boat is blue. {PRIVATE} Good night.")
    assert answer["status"] == "refused" and told in answer["note"]
    assert f"“{PRIVATE}" in answer["note"], answer
    assert "boat" not in answer["note"] and "Good night" not in answer["note"]


async def test_a_refusal_shows_nothing_the_message_did_not_say():
    delivery, _, _ = _delivery()
    more = "Nobody but the treasurer knows that the cabinet is empty."
    with act_event("pass-2", _authority("called")):
        render_graph_row(replace(ELSEWHERE, content=f"{PRIVATE} {more}"), **RENDER)
        note = (await _send(delivery)(text=f"Well: {PRIVATE}"))["note"]
    assert PRIVATE in note
    for hidden in ("treasurer", "private", "dm", ITEM.graph_id, DM_ROOMS):
        assert str(hidden) not in note


async def test_a_refusal_for_another_reason_names_no_earlier_words():
    delivery, _, _ = _delivery()
    delivery._content_checks = True
    with act_event("pass-2", _authority("called")):
        render_graph_row(PLAN, **RENDER)
        send = _send(delivery)
        assert "your own plan" in (await send(text=PRIVATE))["note"]
        note = (await send(text="Call +85200000001 now"))["note"]
    assert note == "A guard blocked the message. Do not repeat the same text."


def test_each_barred_part_is_named_once_under_what_barred_it():
    other = "The second lighthouse committee never meets before the winter market."
    with act_event("pass-2", _authority("called")):
        render_graph_row(replace(PLAN, content=f"{PRIVATE} {other}"), **RENDER)
        render_graph_row(replace(PLAN, graph_id="row-2", content=PRIVATE), **RENDER)
        remember_own_note("a word for this room")
        parts = barred_parts(f"{PRIVATE} And then: {other}")
    assert {what: [p.strip() for p in found] for what, found in parts.items()} == {
        "plan": [PRIVATE, other]}
