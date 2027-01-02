"""A search that also reads what a claim is called: off unless turned on, and first when it fits."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory import wire
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.test_retrieval_scope import AT, BOUNDS, READ
from tests.infra.test_retrieval_scope import scenario as scenario

#: A note that mentions the words asked for in passing, and the note that is about them.
LIFT = "The lift inspector came on Monday and said the boiler repair must wait until it works."
BOILER = "The plumber changes the pump on Tuesday if the part has come."
RELEASE = "We built all of it; the client has yet to agree to the cover."


async def _claims(scenario) -> None:
    # Talks tell which words are common ones, and one that the telling words were said.
    await scenario.exchange("said", "boiler repair, lift inspector, release 8.0.3, approval")
    for turn in range(10):
        await scenario.exchange(f"talk:{turn}", "when and where is it for the two, or does it end")
    await scenario.claim("a-lift", content={"text": LIFT}, title="Lift inspection")
    await scenario.claim("boiler", content={"text": BOILER}, title="Boiler repair")
    await scenario.claim("release", content={"text": RELEASE}, title="Release 8.0.3",
                         attribute="status", value="Waiting for approval")


def _reader(scenario, titles: bool):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.retrieval(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        FakeQueryEmbedder(), None, search_titles=titles, zone=HONG_KONG)


async def _searched(scenario, *, titles: bool, bounds=BOUNDS, **asked) -> list[str]:
    """What her search tool finds; the reader's `retrieve` is what a pass is given beforehand."""
    found = await _reader(scenario, titles).search(
        READ, RetrievalAnchors(**asked), bounds, concerns=frozenset(), as_of=None,
        already_shown=frozenset(), now=await scenario.now())
    assert found.status != "unavailable", found.cause
    return _notes(found)


def _notes(found) -> list[str]:
    return [row.graph_id for row in found.rows if not row.graph_id.startswith("said")]


@pytest.mark.parametrize("query,off,on", [
    ("boiler repair", ["a-lift"], ["boiler", "a-lift"]),
    ("release 8.0.3", [], ["release"]),
    ("waiting for approval", [], ["release"]),
    ("lift inspector", ["a-lift"], ["a-lift"]),
])
async def test_a_search_puts_what_is_called_so_before_what_mentions_it(scenario, query, off, on):
    await _claims(scenario)
    for titles, expected in ((False, off), (True, on)):
        assert await _searched(scenario, titles=titles, query=query) == expected


async def test_a_title_without_spaces_is_found_by_a_word_in_it(scenario):
    await scenario.claim("trip", title="下個月去旅行嘅安排", content={"text": "Generated note"})
    assert await _searched(scenario, titles=True, query="旅行") == ["trip"]
    assert await _searched(scenario, titles=False, query="旅行") == []


@pytest.mark.parametrize("query,off,on", [
    ("when does the boiler repair happen", ["a-lift"], ["boiler", "a-lift"]),
    ("where is release 8.0.3 at", [], ["release"]),
])
async def test_a_whole_question_reaches_a_long_note_by_its_title(scenario, query, off, on):
    await _claims(scenario)
    for titles, expected in ((False, off), (True, on)):
        found = await _reader(scenario, titles).retrieve(
            READ, RetrievalAnchors(query=query), BOUNDS)
        assert found.status != "unavailable", found.cause
        assert _notes(found) == expected


async def test_exact_words_are_still_counted_in_the_note_alone(scenario):
    await _claims(scenario)
    for titles in (False, True):
        assert await _searched(
            scenario, titles=titles, exact_terms=("boiler repair",), kind="claim") == ["a-lift"]


@pytest.mark.parametrize("prefetch", [True, False])
async def test_a_past_moment_does_not_know_a_title_given_later(scenario, prefetch):
    for id_ in ("early", "late"):
        await scenario.claim(id_, content={"text": BOILER}, title="Boiler repair")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "late").values(
            parts_checked_at=AT + timedelta(hours=1)))
    past = replace(BOUNDS, ceiling=AT + timedelta(minutes=1))
    if prefetch:
        found = await _reader(scenario, True).retrieve(
            READ, RetrievalAnchors(query="boiler repair"), past)
        assert [row.graph_id for row in found.rows] == ["early"]
    else:
        assert await _searched(
            scenario, titles=True, bounds=past, query="boiler repair") == ["early"]
