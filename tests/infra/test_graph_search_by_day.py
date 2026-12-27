"""A search by day and by person needs no words: what it lists, and whom a private chat asks for."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import json
from dataclasses import replace
from datetime import timedelta

from nora.agent.room import Room
from nora.memory import ActAuthority
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.domain.acts import Act, ActIdentity, Outcome
from nora.memory.domain.admission_proposals import PassContext
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    scenario,  # noqa: F401
)

DAY = {"since": "2026-11-01", "until": "2026-11-01"}


async def test_a_time_alone_lists_what_is_remembered_of_it(scenario):
    await scenario.claim("claim:that-day", content={"text": "Generated supper"})
    await scenario.claim("claim:before", content={"text": "Generated supper"},
                         asserted_at=AT - timedelta(days=10))
    search = specs(scenario)["graph_search"]
    listed = await search(**DAY)
    assert listed["keys"] == [["claim", "claim:that-day"]]
    empty = await search(since="2026-10-28", until="2026-10-29")
    assert empty["status"] == "nothing_found"


async def test_a_person_and_a_time_list_what_is_remembered_of_both(scenario):
    await pointers(scenario)
    await scenario.claim("claim:theirs", identities=[PERSON])
    await scenario.claim("claim:somebody-elses", identities=[OTHER])
    await scenario.claim("claim:theirs-before", identities=[PERSON],
                         asserted_at=AT - timedelta(days=10))
    listed = await specs(scenario)["graph_search"](person="Fixture reader", **DAY)
    assert listed["keys"] == [["claim", "claim:theirs"]]


async def test_a_plan_is_listed_for_its_own_day_though_it_was_told_before(scenario):
    await scenario.claim("claim:plan", asserted_at=AT - timedelta(days=10), valid_from=AT)
    assert (await specs(scenario)["graph_search"](**DAY))["keys"] == [["claim", "claim:plan"]]


async def test_in_a_private_chat_whoever_shares_a_room_it_reads_may_be_asked_for(scenario):
    await scenario.claim("claim:of-another", identities=[OTHER])
    search = specs(scenario, room_id=DM, scope=None)["graph_search"]
    assert (await search(person=OTHER, **DAY))["keys"] == [["claim", "claim:of-another"]]
    unknown = await search(person="Unknown generated person", **DAY)
    assert "No one by that name" in unknown["note"]


async def test_a_private_chat_whose_people_are_unread_says_so_of_a_name(scenario, monkeypatch):
    seen = Room.scope

    async def unread(room):
        return replace(await seen(room), available=False)

    monkeypatch.setattr(Room, "scope", unread)
    search = specs(scenario, room_id=DM, scope=None)["graph_search"]
    assert (await search(person="Unknown generated person", **DAY))["status"] == "unavailable"


async def test_what_she_did_in_another_room_is_not_listed_in_this_one(scenario):
    """The result of a job states no limits of its own, so it keeps to its room."""
    registration = _registration()
    acts = SqlActStore(scenario.engine, registration)
    clock = await scenario.now() + timedelta(minutes=5)
    for number, room in enumerate((ROOM, OTHER_ROOM)):
        origin = f"signal:{room}"
        act = Act(
            ActIdentity("job.run", f"pass-{number}", 0), "effect", "job",
            ActAuthority(UNIT, PERSON, None, origin, PassContext(
                UNIT, origin, False, "called", "engagement", f"pass-{number}", "trace", "model",
                "code", "instruction", "skill", "config", "identity", "policy")), "unknown", None)
        assert await acts.reserve(act)
        await acts.observe(act, Outcome("done", {"report": f"Generated report {number}"}))
    search = specs(scenario, clock=lambda: clock)["graph_search"]
    since = (clock - timedelta(days=1)).date().isoformat()
    rows = (await search(since=since, kind="item"))["rows"]
    assert "Generated report 0" in rows and "Generated report 1" not in rows
    for asked in ({}, {"person": PERSON}):
        assert "Generated report" not in json.dumps(await search(since=since, **asked)), asked


async def test_what_was_said_in_a_room_is_listed_only_where_its_people_are(scenario):
    await scenario.exchange("exchange:here", "Generated words here", lineage={})
    await scenario.exchange("exchange:other", "Generated words there", room=OTHER_ROOM,
                            person=OTHER, lineage={})
    search = specs(scenario)["graph_search"]
    for asked in ({}, {"kind": "exchange"}):
        assert (await search(**asked, **DAY))["keys"] == [["aggregate", "exchange:here"]], asked


async def test_many_claims_of_a_day_do_not_hide_what_else_is_held_of_it(scenario):
    for number in range(45):
        await scenario.claim(f"claim:{number}")
    await scenario.exchange("exchange:said")
    listed = await specs(scenario)["graph_search"](**DAY)
    kinds = {kind for kind, _ in listed["keys"]}
    assert listed["status"] == "partial" and kinds == {"claim", "aggregate"}
    named = await specs(scenario)["graph_search"](kind="claim", **DAY)
    assert {kind for kind, _ in named["keys"]} == {"claim"}
