"""What an answer is shown: what its search finds, and what the links of that lead to."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_edges import adjacent_ids
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalBounds
from tests.infra.test_graph_query_seed_window import _items
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    PERSON,
    READ,
    SPOKEN,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

ASKED = "loose oven door"
BOUNDS = RetrievalBounds(2, 8, 12, AT - timedelta(days=180), AT + timedelta(days=1))


async def _answer(scenario, *refs: str, query: str = ASKED, bounds=BOUNDS, about="who-asks"):
    """What the pass that answers reads: with the notes about its people beside it."""
    return await scenario.service().retrieve(
        READ, RetrievalAnchors(refs, query=query), bounds, now=AT, claim_subjects=(about,))


def _keys(result) -> list[str]:
    return [row.graph_id for row in result.rows]


async def _talks(scenario, count: int, body: str = ASKED) -> None:
    """Earlier talks, each of one message."""
    keys = [f"talk-{n:02d}" for n in range(count)]
    await _items(scenario, keys, AT, body=body)
    for key in keys:
        await write_edge(scenario, key, f"{key}-message", "cites", writer="SqlExchanges")


async def test_a_note_on_what_a_talk_said_is_there_when_the_search_could_fill_every_place(scenario):
    await _talks(scenario, 30)
    await scenario.claim("fixed-in-may", content={"text": "Repaired in May"})
    await write_edge(scenario, "fixed-in-may", "talk-29-message", "cites")

    result = await _answer(scenario, "talk-29")

    assert "fixed-in-may" in _keys(result)
    assert len(result.rows) == BOUNDS.rows, "the search has every place no link takes"
    assert "rows" in result.limits


async def test_what_links_lead_to_has_the_places_a_search_leaves(scenario):
    await scenario.entity("oven")
    await _talks(scenario, 1)
    for n in range(8):
        await scenario.claim(f"note-{n}", content={"text": "Unlike"})
        await write_edge(scenario, f"note-{n}", "oven", "about")

    result = await _answer(scenario, "oven")

    assert {f"note-{n}" for n in range(8)} | {"oven", "talk-00"} == set(_keys(result))


@pytest.mark.parametrize("entity", ["thing", "person"])
async def test_a_talk_leads_through_what_it_is_about_to_the_other_talk_about_it(scenario, entity):
    await scenario.entity("between", **(
        {} if entity == "thing" else {"pointer_kind": "identity", "pointer_ref": PERSON}))
    await _talks(scenario, 30)
    await scenario.exchange("other-talk", "Ordered a hinge", at=AT - timedelta(days=60))
    for talk in ("talk-29", "other-talk"):
        await write_edge(scenario, talk, "between", "about")
    # What is one step away could fill every place too.
    for n in range(8):
        await scenario.claim(f"note-{n}", content={"text": "Unlike"})
        await write_edge(scenario, f"note-{n}", "talk-29-message", "cites")

    result = await _answer(scenario, "talk-29", bounds=replace(BOUNDS, fan_out=10))

    assert "other-talk" in _keys(result)


async def test_a_talk_stands_for_its_messages(scenario):
    await _talks(scenario, 2)
    await scenario.claim("note", content={"text": "Unlike"})
    for talk in ("talk-00", "talk-01"):
        await write_edge(scenario, "note", f"{talk}-message", "cites")

    result = await _answer(scenario, "talk-00", query="")

    assert sorted(_keys(result)) == ["note", "talk-00", "talk-01"]


@pytest.mark.parametrize("found_first", ["talk", "messages"])
async def test_a_talk_of_many_messages_takes_one_place_however_it_is_reached(scenario, found_first):
    await scenario.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    await _talks(scenario, 30)
    # Together more messages than one step has links for.
    spoken, long = [], {f"long-{n}" for n in range(10)}
    for talk in sorted(long):
        spoken.append(await scenario.exchange(talk, "Unlike", at=AT - timedelta(hours=1)))
        for n in range(7):
            spoken.append(f"{talk}-{n}")
            await scenario.item(spoken[-1], "Unlike", at=AT - timedelta(minutes=50 - n))
            await write_edge(scenario, talk, spoken[-1], "cites", writer="SqlExchanges")
    for key in spoken:
        await write_edge(scenario, key, "ben", "about", occurred_at=AT - timedelta(minutes=50))
    if found_first == "talk":
        for talk in long:
            await write_edge(scenario, talk, "ben", "about", occurred_at=AT)

    result = await _answer(scenario, "ben", bounds=replace(BOUNDS, fan_out=20))

    assert len(long & set(_keys(result))) > 1
    assert not [row for row in result.rows if row.source == "messages"]
    assert len(result.rows) == BOUNDS.rows, "the freed places are used"


async def test_what_was_said_since_a_note_comes_as_its_talk(scenario):
    await scenario.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.claim("of-ben", asserted_at=AT - timedelta(days=9))
    await write_edge(scenario, "of-ben", "ben", "about", asserted_at=AT - timedelta(days=9))
    since = await scenario.exchange("since", "Unlike", at=AT - timedelta(days=2))
    await write_edge(scenario, since, "ben", "about", occurred_at=AT - timedelta(days=2))

    result = await _answer(scenario, "of-ben", query="", bounds=replace(BOUNDS, depth=1))

    assert set(_keys(result)) == {"of-ben", "ben", "since"}


async def test_a_note_that_gets_a_place_late_comes_with_what_was_said_since(scenario):
    await scenario.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    await _talks(scenario, 7)
    await scenario.claim("late", content={"text": "One oven among many other words, no more"},
                         asserted_at=AT - timedelta(days=9))
    await write_edge(scenario, "late", "ben", "about", asserted_at=AT - timedelta(days=9))
    since = await scenario.exchange("since", "Unlike", at=AT - timedelta(days=2))
    await write_edge(scenario, since, "ben", "about", occurred_at=AT - timedelta(days=2))

    result = await _answer(scenario)

    assert [row.graph_id for row in result.rows if row.distance == 0][-1] == "late"
    assert "since" in _keys(result)


@pytest.mark.parametrize("start", ["ben", "seen"])
async def test_a_talk_that_was_taken_back_leads_nowhere_and_keeps_no_other_message(scenario, start):
    """Ben's message may be read; the talk it was in may not, for Cat's line in it was hidden."""
    for who, ref in (("ben", PERSON), ("cat", OTHER)):
        await scenario.entity(who, pointer_kind="identity", pointer_ref=ref)
    await scenario.exchange("taken-back", "Unlike")
    await scenario.item("seen", "Unlike")
    await write_edge(scenario, "taken-back", "seen", "cites", writer="SqlExchanges")
    await write_edge(scenario, "seen", "ben", "about", occurred_at=AT)
    await write_edge(scenario, "taken-back", "cat", "about", occurred_at=AT)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id == "taken-back-message").values(hidden_at=1))

    result = await _answer(scenario, start, query="")

    assert "seen" in _keys(result)
    assert not {"taken-back", "taken-back-message", "cat"} & set(_keys(result))
    assert (result.status, result.cause) == ("partial", "aggregate_input_revoked")


async def test_a_talk_that_was_taken_back_leads_nowhere_and_takes_no_place(scenario):
    await scenario.entity("oven")
    await scenario.exchange("taken-back", "Unlike")
    await write_edge(scenario, "taken-back", "oven", "about")
    await scenario.claim("other")
    await scenario.claim("older", asserted_at=AT - timedelta(days=1))
    await write_edge(scenario, "older", "oven", "about", asserted_at=AT - timedelta(days=1))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id == "taken-back-message").values(hidden_at=1))

    result = await _answer(scenario, "taken-back", "other", query="")

    assert _keys(result) == ["other"] and result.cause == "aggregate_input_revoked"
    hub = await _answer(scenario, "oven", query="", bounds=replace(BOUNDS, rows=2, depth=1))
    assert _keys(hub) == ["oven", "older"] and hub.cause == "aggregate_input_revoked"


@pytest.mark.parametrize("how", ["retired", "later"])
async def test_a_message_that_was_not_in_the_talk_leads_it_nowhere(scenario, how):
    begun, clock = AT - timedelta(days=5), AT - timedelta(days=1)
    await scenario.exchange("talk", "Unlike", at=begun)
    await scenario.item("elsewhere", "Unlike", at=begun)
    await write_edge(scenario, "talk", "elsewhere", "cites", writer="SqlExchanges", **(
        {"state": "retired", "asserted_at": begun} if how == "retired" else {"asserted_at": AT}))
    await scenario.claim("on-the-other", asserted_at=begun)
    await write_edge(scenario, "on-the-other", "elsewhere", "cites", asserted_at=begun)
    bounds = replace(BOUNDS, ceiling=clock if how == "later" else None)

    assert _keys(await _answer(scenario, "talk", query="", bounds=bounds)) == ["talk"]
    beside = await _answer(scenario, "on-the-other", query="", bounds=bounds)
    assert set(_keys(beside)) == {"on-the-other", "elsewhere"}
    # Such a link takes no place among those that are followed either.
    time = GraphReadTime(clock, event_ceiling=bounds.ceiling)
    async with scenario.engine.connect() as conn:
        for start in ("talk", "on-the-other"):
            links = {row.id for row in await conn.execute(
                adjacent_ids(UNIT, (start,), (), time, 9, talks=True))}
            assert "edge:cites:talk:elsewhere" not in links
            assert ("edge:cites:on-the-other:elsewhere" in links) is (start == "on-the-other")


async def test_a_read_that_is_no_context_takes_the_nearest_first(scenario):
    await scenario.entity("oven")
    for n in range(10):
        await scenario.claim(f"note-{n}")
        await write_edge(scenario, f"note-{n}", "oven", "about")
        await scenario.entity(f"far-{n}")
        await write_edge(scenario, f"note-{n}", f"far-{n}", "about")

    result = await scenario.service().retrieve(
        READ, RetrievalAnchors(("oven",)), replace(BOUNDS, fan_out=10), now=AT)

    assert [row.distance for row in result.rows] == [0, *[1] * 10, 2]


async def test_a_read_that_is_no_context_puts_nothing_first_for_being_reached_twice(scenario):
    for seed in ("a", "b"):
        await scenario.entity(seed)
    for hours, (note, about) in enumerate((("of-a", "a"), ("of-b", "b"), ("of-both", "ab"))):
        await scenario.claim(note, asserted_at=AT - timedelta(hours=hours))
        for seed in about:
            await write_edge(scenario, note, seed, "about")

    result = await scenario.service().retrieve(READ, RetrievalAnchors(("a", "b")), BOUNDS, now=AT)

    assert _keys(result) == ["a", "b", "of-a", "of-both", "of-b"]


async def test_a_long_talk_still_leads_to_what_it_is_about(scenario):
    await scenario.entity("oven")
    await _talks(scenario, 70)
    await scenario.exchange("long", "Unlike")
    for n in range(70):
        await write_edge(scenario, "long", f"talk-{n:02d}-message", "cites", writer="SqlExchanges")
    await write_edge(scenario, "long", "oven", "about")

    assert "oven" in _keys(await _answer(scenario, "long", query=""))


async def test_a_hub_leads_to_its_newest_and_leaves_room_for_the_links_of_others(scenario):
    for hub in ("hub", "small"):
        await scenario.entity(hub)
    # The newest have the last IDs, and there are more than one read follows.
    for n in range(90):
        at = AT - timedelta(hours=90 - n)
        await scenario.claim(f"note-{n:02d}", asserted_at=at)
        await write_edge(scenario, f"note-{n:02d}", "hub", "about", asserted_at=at)
    for n, at in (("old", AT - timedelta(days=9)), ("new", AT)):
        await scenario.exchange(f"talk-{n}", at=at)
        await write_edge(scenario, f"talk-{n}", "hub", "about", occurred_at=at, lineage=SPOKEN)
    await scenario.social("a-post", PERSON)
    await write_edge(scenario, "a-post", "hub", "about", occurred_at=AT)
    # Older than every link of the hub, so that only its own turn brings it in.
    await scenario.claim("z-of-the-small-one", asserted_at=AT - timedelta(days=9))
    await write_edge(scenario, "z-of-the-small-one", "small", "about",
                     asserted_at=AT - timedelta(days=9))

    result = await _answer(
        scenario, "hub", "small", query="", bounds=replace(BOUNDS, depth=1))

    assert set(_keys(result)) == {
        "hub", "small", "a-post", "talk-new", *(f"note-{n}" for n in range(84, 90)),
        "z-of-the-small-one"}
    fewer = await _answer(
        scenario, "hub", "small", query="", bounds=replace(BOUNDS, depth=1, rows=4))
    assert set(_keys(fewer)) == {"hub", "small", "a-post", "z-of-the-small-one"}


async def test_a_note_shown_beside_takes_no_place_and_leads_on(scenario):
    await scenario.entity("who-asks", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.claim("of-ben")
    await write_edge(scenario, "of-ben", "who-asks", "about")
    await scenario.exchange("where-it-was-said", "Unlike")
    await write_edge(scenario, "of-ben", "where-it-was-said-message", "cites")

    result = await _answer(scenario, "who-asks", query="", bounds=replace(BOUNDS, rows=2))

    assert result.claims is not None and _keys(result.claims) == ["of-ben"]
    assert set(_keys(result)) == {"who-asks", "where-it-was-said"}
