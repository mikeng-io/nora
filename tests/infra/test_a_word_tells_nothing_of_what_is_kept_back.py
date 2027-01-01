"""Searches by words, beside messages and talks that are kept back: nobody learns from an answer
that a word stands in one of them."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.acquaintances import Before
from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST, REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.query_engine_matches import exact_matches, ranked_matches
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, SeedWindow
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.nothing_lost import give
from tests.infra.test_graph_query_seed_window import _engine
from tests.infra.test_retrieval_scope import AT, PERSON, READ, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

TIME = GraphReadTime(AT + timedelta(days=1), seed_window=SeedWindow(
    AT - timedelta(days=30), AT + timedelta(days=1)))
BUDGET = GraphReadBudget(64, 128, 128, 64, 12)


async def _holding(scenario, word, *, closed=frozenset()):
    async with _engine(scenario).open_audience(READ, frozenset(), TIME, BUDGET) as read:
        give(read, replace(read._clearance, before=Before(records=closed)))
        found = await exact_matches(read, RetrievalAnchors(exact_terms=(word,)))
        return found.status, [row.graph_id for row in found.values], found.stop, found.cause


@pytest.mark.parametrize("kept_back", ["hidden", "forgotten", "held before they joined"])
async def test_a_word_of_a_message_that_is_kept_back_is_as_one_nobody_said(scenario, kept_back):
    """The talk it was said in is there for whoever asks for a word that may be known."""
    await scenario.exchange("talk", "the lantern is packed")
    await scenario.item("lost", "a harbour trip", at=AT + timedelta(minutes=1))
    await write_edge(scenario, "talk", "lost", "cites", writer="SqlExchanges")
    assert (await _holding(scenario, "harbour"))[1] == ["talk"]
    closed = frozenset()
    if kept_back == "hidden":
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.graph_id == "lost").values(hidden_at=1))
    elif kept_back == "forgotten":
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                id="forget-lost", unit=UNIT, kind="item"))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="forget-lost", unit=UNIT, author=PERSON, delete_now=False,
                targets=["lost"], asserted_at=AT))
    else:
        closed = frozenset({"lost"})
    nobody = await _holding(scenario, "mountain", closed=closed)
    assert await _holding(scenario, "harbour", closed=closed) == nobody == ("ok", [], None, None)


@pytest.mark.beside_closed_rows("query_engine_matches.ranked_matches",
                                "query_engine_matches.exact_matches")
async def test_how_rare_a_word_is_is_counted_in_what_may_be_told_alone(scenario):
    """Twice as many talks would leave the lantern too common beside the harbour to be found."""
    for turn, said in enumerate(("lantern harbour", "lantern harbour", "lantern", "a walk")):
        await scenario.exchange(f"talk-{turn}", said, at=AT - timedelta(hours=turn))
    await scenario.claim("note", content={"text": "the lantern"})
    async with _engine(scenario).open_audience(READ, frozenset(), TIME, BUDGET) as read:
        found = await ranked_matches(
            read, RetrievalAnchors(query="lantern harbour", kind="claim"), 10)
        await exact_matches(read, RetrievalAnchors(exact_terms=("lantern",)))
    assert [row.graph_id for row in found.values] == ["note"]


async def test_a_search_for_nobody_keeps_to_what_it_asks_for(scenario):
    """Also where it looks in every room, and where another unit has a row of the same name."""
    for key, person in (("note-here", "person-a"), ("note-other", "person-b")):
        await scenario.claim(key, content={"text": "cedar lantern"}, identities=[person])
    async with _engine(scenario).open_operator(UNIT, TIME, BUDGET) as read:
        found = await ranked_matches(read, RetrievalAnchors(
            query="cedar lantern", kind="claim", person_ids=("person-a",)), 10)
    assert [row.graph_id for row in found.values] == ["note-here"]
