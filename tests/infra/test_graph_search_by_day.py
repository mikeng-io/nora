"""A search by day and by person needs no words: what it lists, and whom a private chat asks for."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from datetime import timedelta

from tests.infra.test_graph_read_tools import specs
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    PERSON,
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
