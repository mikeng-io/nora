"""A refused message says what it repeats, in words Nora wrote herself, and speaks of nothing that
she was not shown in the pass. The examples are invented."""

import json
from dataclasses import replace

import pytest

from nora.agent.egress import barred_parts
from nora.agent.room import Room
from nora.agent.tool_deps import ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.memory import act_event, remember_internal, seed_pass_shown
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.persons import Persons
from tests.unit.test_engagement_egress import PRIVATE, _authority, _delivery
from tests.unit.test_graph_row_render import ITEM, RENDER

PLAIN = "A guard blocked the message. Do not repeat the same text."
LINK = "https://example.org/the-lighthouse-committee-meets-beside-the-blue-cabinet"


def _kept(kind, content):
    return replace(ITEM, source="nora_pass_output",
                   content={"output_kind": kind, "content": [content]})


def _call(**call):
    return _kept("tool_call", json.dumps(call))


PLAN = replace(ITEM, kind="intention", state="open", content=f"Tell them: {PRIVATE}")
NOTE = replace(ITEM, kind="aggregate", source="graph_deed", content={
    "text": "Proactive pass.", "handoff_note": {"text": PRIVATE, "do_not_share": True}})
CHAT = replace(ITEM, content=PRIVATE, exposure="external", origin_room="dm", room_id="signal:dm")
TALK = replace(CHAT, kind="aggregate", source="graph_exchange")


def _send(delivery):
    people = Persons(by_person={}, index={})
    room = Room(platform="signal", conversation_id="room", roster_source=None, persons=people)
    return next(tool.call for tool in build_tool_specs(deps=ToolDeps(turn=TurnDeps(
        store=None, conversation_id="room", conversation_type="group", persons=people,
        deliverer=delivery, metrics=delivery._metrics, room=room,
    ))) if tool.name == "message_send")


def _show(row, *, seen=True):
    render_graph_row(row, **RENDER)
    if seen:
        seed_pass_shown(row.shown_ids())


async def refused(text, *rows, seen=True, delivery=None):
    delivery = delivery or _delivery()[0]
    with act_event("pass-2", _authority("called")):
        for row in rows:
            _show(row, seen=seen)
        answer = await _send(delivery)(text=text)
    assert answer["status"] == "refused"
    return answer["note"]


@pytest.mark.parametrize(("row", "told"), [
    (PLAN, "your own plan"),
    (_kept("expression", PRIVATE), "an earlier text of yours"),
    (_call(tool="message_send", arguments={"text": PRIVATE}), "an earlier text of yours"),
    (_call(tool="web_fetch", result=PRIVATE), "kept of an earlier pass"),
    (NOTE, "kept of an earlier pass"),
    (CHAT, "something you may not tell here"),
])
async def test_a_refusal_says_what_was_hit_and_which_words_of_the_message(row, told):
    note = await refused(f"The boat is blue. {PRIVATE} Good night.", row)
    assert told in note and f"“{PRIVATE}" in note, note
    assert "boat" not in note and "Good night" not in note


async def test_a_refusal_shows_nothing_the_message_did_not_say():
    more = "Nobody but the treasurer knows that the cabinet is empty."
    note = await refused(f"Well: {PRIVATE}", replace(CHAT, content=f"{PRIVATE} {more}"))
    assert PRIVATE in note
    for hidden in ("treasurer", "private", "signal", "dm", ITEM.graph_id, "fixture-person"):
        assert hidden not in note


@pytest.mark.parametrize("row", [PLAN, CHAT, _kept("expression", PRIVATE)])
async def test_a_row_she_was_not_shown_is_never_spoken_of(row):
    """A search bars the words of rows it then leaves out to fit its length."""
    assert await refused(PRIVATE, row, seen=False) == PLAIN


async def test_a_talk_whose_end_may_be_cut_is_never_spoken_of():
    assert await refused(PRIVATE, TALK) == PLAIN


async def test_a_room_summary_of_another_place_is_never_spoken_of():
    with act_event("pass-2", _authority("called")):
        remember_internal(PRIVATE, "a-claim")
        seed_pass_shown(["a-claim"])
        assert barred_parts(PRIVATE) == {}


async def test_a_link_that_code_added_is_not_quoted_as_her_words():
    delivery, _, _ = _delivery()
    delivery._links.attach(LINK)
    row = replace(PLAN, content=f"{PRIVATE} {LINK}")
    assert await refused("Here is the page.", row, delivery=delivery) == PLAIN
    note = await refused(PRIVATE, row, delivery=delivery)
    assert PRIVATE in note and "example.org" not in note


async def test_a_refusal_for_another_reason_names_no_earlier_words():
    delivery, _, _ = _delivery()
    delivery._content_checks = True
    assert "your own plan" in await refused(PRIVATE, PLAN, delivery=delivery)
    assert await refused("Call +85200000001 now", PLAN, delivery=delivery) == PLAIN


async def test_each_part_is_named_once_under_what_barred_it():
    other = "The second lighthouse committee never meets before the winter market."
    with act_event("pass-2", _authority("called")):
        _show(replace(PLAN, content=f"{PRIVATE} {other}"))
        _show(replace(PLAN, graph_id="row-2", content=PRIVATE))
        parts = barred_parts(f"{PRIVATE} And then: {other}")
    assert {what: [p.strip() for p in found] for what, found in parts.items()} == {
        "plan": [PRIVATE, other]}
