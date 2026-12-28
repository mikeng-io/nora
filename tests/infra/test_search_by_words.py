"""A search by words: a rare word counts for more than common ones, words and meaning share the
places, and nothing that may not be told shows itself in what comes back."""

from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM, FORGET_REQUEST, GRAPH_SEARCH, REGISTRY
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    SPOKEN,
    UNIT,
)
from tests.infra.test_retrieval_scope import scenario as scenario

MODEL = "generated-model"
HERE, ELSEWHERE = f"signal:{ROOM}", f"signal:{OTHER_ROOM}"
EARLIER = ("Ben: the kayak has a crack near the seat again\nTracy: 下次划艇之前要搵人補返隻船\n"
           "Ben: Tom's workshop does fibreglass, I will ask on Friday")
LATER = ("May: I was thinking about the long weekend and whether we should all go somewhere, "
         "since the weather looks fine and nobody has to work on Monday. Tracy said she would like "
         "to be on the water, but did the kayak ever get repaired? 我怕隻船未補返, and if not "
         "then we need another plan, maybe the beach or a walk, and somebody has to book lunch.")


async def _claim(scenario, key: str, text: str, **more) -> None:
    await scenario.claim(key, content={"text": text}, **({"lineage": SPOKEN} | more))


async def _everyday(scenario, count: int = 40) -> None:
    for turn in range(count):
        await _claim(scenario, f"claim:day-{turn}", f"Ben and May: game on Friday {turn}")


async def _tool(scenario, query: str) -> list[str]:
    found = await specs(scenario)["graph_search"](query=query)
    return [key for _, key in found.get("keys", ())]


async def _gathered(scenario, query: str) -> list[str]:
    """What the words of `query` bring to a pass before it begins."""
    found = await scenario.service().retrieve(READ, RetrievalAnchors(query=query), BOUNDS)
    assert found.status != "unavailable", found.cause
    return [row.graph_id for row in found.rows]


@pytest.mark.parametrize("searched", [_tool, _gathered])
async def test_a_rare_word_counts_for_more_than_three_common_ones(scenario, searched):
    await _everyday(scenario)
    await _claim(scenario, "claim:rare", "Tom sold the harmonica")
    assert (await searched(scenario, "ben game friday harmonica"))[0] == "claim:rare"


@pytest.mark.parametrize("searched", [_tool, _gathered])
@pytest.mark.parametrize("query", [
    "獅子山", "上次去獅子山影嘅相喺邊", "邊個話 Tracy 去獅子山", "貓"])
async def test_a_phrase_inside_text_without_spaces_is_found(scenario, searched, query):
    for turn in range(20):
        await _claim(scenario, f"claim:day-{turn}", f"今晚大家一齊食飯傾偈{turn}")
    await _claim(scenario, "claim:hill", "阿May話星期六同隻貓行獅子山但係驚落雨")
    assert await searched(scenario, query) == ["claim:hill"]


@pytest.mark.parametrize("searched", [_tool, _gathered])
async def test_a_long_talk_finds_the_earlier_talk_about_the_same(scenario, searched):
    await _everyday(scenario)
    await scenario.exchange("talk:kayak", EARLIER, at=AT - timedelta(days=9))
    assert (await searched(scenario, LATER))[0] == "talk:kayak"


async def test_the_longer_of_two_rows_with_a_word_comes_after(scenario):
    await _claim(scenario, "claim:a-long", "Mia bought a tent. " + "It rained and we waited. " * 20)
    await _claim(scenario, "claim:b-short", "Mia bought a tent.")
    assert await _tool(scenario, "tent") == ["claim:b-short", "claim:a-long"]


async def _told(scenario, key: str) -> None:
    await _claim(scenario, key, "the violin and the violin case")


async def _in_another_room(scenario, key: str) -> None:
    await _claim(scenario, key, "the violin", origin_room=ELSEWHERE,
                 lineage=Lineage.of({ROW: (message(ELSEWHERE),)}).to_json())


async def _partly_from_another_room(scenario, key: str) -> None:
    # The search looks at its first source alone; only the check after it refuses the row.
    await _claim(scenario, key, "the violin", origin_room=HERE,
                 lineage=Lineage.of({ROW: (message(HERE), message("signal:zz-private"))}).to_json())


async def _hidden(scenario, key: str) -> None:
    await _told(scenario, key)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == key).values(state="hidden"))


async def _forgotten(scenario, key: str) -> None:
    await _told(scenario, key)
    async with scenario.engine.begin() as conn:
        request = f"forget-{key}"
        await conn.execute(sa.insert(REGISTRY).values(id=request, unit=UNIT, kind="item"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id=request, unit=UNIT, author=PERSON, targets=[key], delete_now=False,
            asserted_at=AT))


@pytest.mark.parametrize("searched", [_tool, _gathered])
@pytest.mark.parametrize("closed", [
    _in_another_room, _partly_from_another_room, _hidden, _forgotten])
async def test_what_may_not_be_told_changes_nothing_that_comes_back(scenario, searched, closed):
    # Each word is in one row, so by its rarity neither row is before the other.
    await _everyday(scenario)
    await _claim(scenario, "claim:a", "Tom sold the violin")
    await _claim(scenario, "claim:b", "Tom sold the guitar")
    query = "violin guitar"
    before = await searched(scenario, query)
    assert before == ["claim:a", "claim:b"]
    for turn in range(12):
        await closed(scenario, f"claim:closed-{turn}")
    assert await searched(scenario, query) == before
    # As many rows that may be told do make the word common.
    for turn in range(12):
        await _told(scenario, f"claim:told-{turn}")
    assert (await searched(scenario, query))[0] == "claim:b"


async def test_a_question_in_another_language_keeps_its_place_beside_many_words(scenario):
    for turn in range(BOUNDS.rows + 5):
        await _claim(scenario, f"claim:words-{turn}", f"Who fixed the bicycle {turn}")
    await _claim(scenario, "claim:meant", "阿Tom上星期整返好架單車")
    async with scenario.engine.begin() as conn:
        # The question's vector, as the shared fake gives it to every text.
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == "claim:meant",
        ).values(embedding=[1.0] + [0.0] * 2047, embedding_model=MODEL))
    found = await scenario.service(model=MODEL).retrieve(
        READ, RetrievalAnchors(query="who fixed the bicycle"), BOUNDS)
    keys = [row.graph_id for row in found.rows]
    assert len(keys) == BOUNDS.rows and "claim:meant" in keys
