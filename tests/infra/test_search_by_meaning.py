"""A question is asked by its words and by its meaning. What only the meaning found is near: it is
named so, takes no place from what the words found, and answers only if whoever asked says so."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import math
from collections import Counter
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory.adapters import retrieval_store
from nora.memory.adapters.query_engine_find import find
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import NEAR_ROWS
from tests.infra.test_graph_read_tools import NOW, specs
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    OTHER_ROOM,
    PERSON,
    scenario,  # noqa: F401
    write_edge,
)

MODEL = "generated-model"
ROWS = declaration("called").bounds(NOW).rows
QUESTION = "generated barbecue gathering"
NEAR = "Found by a near meaning and not by the words"


class _Embedder:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail, self.asked = fail, 0

    async def embed_query(self, _text: str) -> list[float]:
        self.asked += 1
        if self.fail is not None:
            raise self.fail
        return _at(0.0)


def _at(distance: float) -> list[float]:
    """A vector at that cosine distance from the question's."""
    near = 1.0 - distance
    return [near, math.sqrt(1.0 - near * near), *([0.0] * 2046)]


async def _claim(scenario, key: str, distance: float, text: str = "Zzyx", **more) -> None:
    await scenario.claim(key, content={"text": text}, **more)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == key,
        ).values(embedding=_at(distance), embedding_model=MODEL))


async def _search(scenario, embedder=None, **asked):
    tools = specs(scenario, embedder=embedder or _Embedder(), model=MODEL)
    return await tools["graph_search"](**({"query": QUESTION} | asked))


def _keys(result) -> list[str]:
    return [key for _, key in result.get("keys", ())]


@pytest.mark.beside_closed_rows("query_engine_matches.ranked_matches")
async def test_a_note_in_other_words_is_found_and_named_as_near(scenario):
    await _claim(scenario, "claim:near", 0.45)
    await _claim(scenario, "claim:far", 0.55)
    result = await _search(scenario)
    assert (result["status"], _keys(result)) == ("ok", ["claim:near"])
    assert f"{NEAR}: claim:near." in result["note"]


async def test_what_the_words_found_stands_beside_what_is_near(scenario):
    await _claim(scenario, "claim:words", 0.9, QUESTION)
    for turn in range(8):
        await _claim(scenario, f"claim:near-{turn}", 0.1 + turn / 100)
    result = await _search(scenario)
    assert set(_keys(result)) == {"claim:words", *(f"claim:near-{turn}" for turn in range(5))}
    assert "claim:words" not in result["note"].partition(NEAR)[2]


async def test_neither_takes_the_others_places(scenario):
    for turn in range(ROWS):
        await _claim(scenario, f"claim:words-{turn}", 0.9, QUESTION)
    for turn in range(NEAR_ROWS):
        await _claim(scenario, f"claim:near-{turn}", 0.1)
    found = Counter(key.partition("-")[0] for key in _keys(await _search(scenario)))
    assert found == {"claim:words": ROWS, "claim:near": NEAR_ROWS}


async def test_what_is_new_about_a_match_keeps_its_place(scenario):
    for turn in range(ROWS - 1):
        await _claim(scenario, f"claim:words-{turn}", 0.9, QUESTION)
    for turn in range(NEAR_ROWS):
        await _claim(scenario, f"claim:near-{turn}", 0.1)
    await scenario.entity("entity:topic")
    await scenario.item("item:new", at=AT + timedelta(hours=1))
    for source in ("claim:words-0", "item:new"):
        await write_edge(scenario, source, "entity:topic", "about")
    found = _keys(await _search(scenario))
    assert "item:new" in found and len(found) == ROWS + NEAR_ROWS


async def test_what_both_found_is_no_near_row(scenario):
    await _claim(scenario, "claim:both", 0.1, QUESTION)
    result = await _search(scenario)
    assert _keys(result) == ["claim:both"] and NEAR not in result["note"]


async def test_nothing_near_is_nothing_found(scenario):
    await _claim(scenario, "claim:far", 0.55)
    assert (await _search(scenario))["status"] == "nothing_found"


async def test_what_may_not_be_told_is_not_near_and_takes_no_place(scenario):
    for turn in range(8):
        await _claim(scenario, f"claim:closed-{turn}", 0.05, identities=[OTHER],
                     origin_room=f"signal:{OTHER_ROOM}")
    await _claim(scenario, "claim:near", 0.45)
    result = await _search(scenario)
    assert _keys(result) == ["claim:near"] and "closed" not in str(result)


async def test_exact_words_that_nothing_holds_stay_counted_as_none(scenario):
    await _claim(scenario, "claim:near", 0.2)
    result = await _search(scenario, exact_terms=["absent"])
    assert (result["match_count"], _keys(result)) == (0, ["claim:near"])
    assert f"{NEAR}: claim:near." in result["note"]


async def test_without_the_meaning_the_words_still_answer_and_it_is_said(scenario):
    down = _Embedder(ConnectionError("down"))
    assert (await _search(scenario, down))["cause"] == "query_embedding_failed"
    await _claim(scenario, "claim:words", 0.9, QUESTION)
    result = await _search(scenario, down)
    assert (result["status"], _keys(result)) == ("partial", ["claim:words"])


@pytest.mark.parametrize("fault", ["at once", "while the rows come"])
async def test_a_failed_look_for_the_meaning_leaves_what_the_words_found(
    scenario, monkeypatch, fault,
):
    real = retrieval_store.ranked_matches

    async def broken(read, *asked, embedding=None, **more):
        if embedding is None:
            return await real(read, *asked, **more)
        n = sa.func.generate_series(1, 300).column_valued("n")
        gone = sa.literal(0) if fault == "at once" else 200 - n
        return (await find(read, sa.select(
            sa.cast(1 / gone, sa.Text).label("id")).order_by(n), None)).answer()

    monkeypatch.setattr(retrieval_store, "ranked_matches", broken)
    assert (await _search(scenario))["status"] == "unavailable"
    await _claim(scenario, "claim:words", 0.9, QUESTION)
    result = await _search(scenario)
    assert (result["status"], _keys(result)) == ("partial", ["claim:words"])


@pytest.mark.parametrize("asked", [
    {"kind": "message"}, {"sender": PERSON}, {"query": "", "kind": "claim"}])
async def test_a_search_of_messages_or_without_words_asks_for_no_meaning(scenario, asked):
    await _claim(scenario, "claim:near", 0.2)
    embedder = _Embedder()
    result = await _search(scenario, embedder, **asked)
    assert embedder.asked == 0 and NEAR not in result["note"]
