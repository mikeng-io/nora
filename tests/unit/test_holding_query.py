"""How a query over holdings goes on, and what it says of itself: where it stopped, what it could
not read, and that there is no answer where nobody could say what may be shown."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import pytest

from nora.memory.app.api_reads import Unsettled
from nora.memory.app.holding_query import Reached, find
from nora.memory.app.holdings import _whole_ways
from nora.memory.domain.query_engine import (
    LINKS_UNREAD,
    GraphEdge,
    GraphReadResult,
    GraphRow,
    GraphStep,
    GraphStop,
)

FAILED: GraphReadResult[Any] = GraphReadResult("partial", cause="statement_failed")
CLOSED: GraphReadResult[Any] = GraphReadResult("unavailable", cause="access_view_unavailable")


def _row(key: str) -> GraphRow:
    kind = "item" if key.startswith("item") else "claim"
    return GraphRow("unit", key, kind, kind, "live", None)


class _Read:
    """A member read whose every answer is given: what words and meaning find, and the links."""

    def __init__(self, links: dict[str, list[str]] | None = None, **answers: Any) -> None:
        self.links, self.answers = links or {}, answers
        self.left_out = answers.get("left_out")

    def _said(self, name: str, keys: Collection[str]) -> GraphReadResult[GraphRow]:
        given = self.answers.get(name, keys)
        return given if isinstance(given, GraphReadResult) else GraphReadResult(
            "ok", tuple(map(_row, given)))

    async def current_found(self, ids: tuple[str, ...]) -> GraphReadResult[GraphRow]:
        return self._said("named", ids)

    async def by_words(self, words: str, places: int) -> GraphReadResult[GraphRow]:
        return self._said("words", ())

    async def by_meaning(
        self, words: str, meaning: list[float], places: int,
    ) -> GraphReadResult[GraphRow]:
        return self._said("meaning", ())

    async def around(
        self, rows: tuple[str, ...], seen: Collection[str], places: int,
    ) -> GraphReadResult[GraphStep]:
        if "walk" in self.answers:
            return self.answers["walk"]
        return GraphReadResult("ok", tuple(
            GraphStep(row, GraphEdge(row, to, "draws_on"), _row(to))
            for row in rows for to in self.links.get(row, ()) if to not in seen))


async def _find(read: _Read, **asked: Any) -> Any:
    return await find(read, **{  # type: ignore[arg-type]
        "words": None, "meaning": None, "ids": (), "places": 10, **asked})


async def test_every_way_is_whole_and_the_nearest_of_what_was_worked_out_comes_first() -> None:
    read = _Read({"a": ["item-1", "b"], "b": ["c"], "c": ["a"]})
    reached = await _find(read, ids=("a",))
    assert reached.in_order() == ("a", "b", "c", "item-1")
    assert [edge.target for edge in reached.ways["c"]] == ["b", "c"]
    assert not reached.limits and not reached.unread


async def test_what_is_found_leaves_places_for_what_links_lead_to_and_gets_the_rest() -> None:
    found = [f"found-{number}" for number in range(6)]
    led = await _find(_Read({"found-0": ["led-0", "led-1"]}, words=found), words="w", places=6)
    assert set(led.ways) == {*found[:4], "led-0", "led-1"} and set(led.limits) == {"rows"}
    alone = await _find(_Read(words=found), words="w", places=6)
    assert set(alone.ways) == set(found) and not alone.limits


@pytest.mark.parametrize(("answers", "unread", "limits"), [
    ({"words": FAILED, "meaning": ["m"]}, {"words"}, set()),
    ({"words": ["w"], "meaning": FAILED}, {"meaning"}, set()),
    ({"words": ["w"], "walk": FAILED}, {"walk"}, set()),
    ({"words": ["w"], "left_out": LINKS_UNREAD}, {"access"}, set()),
    ({"words": GraphReadResult("ok", (_row("w"),), GraphStop("lexical", "breadth"))},
     set(), {"search"}),
    ({"words": ["w"], "walk": GraphReadResult("ok", (), GraphStop("edges", "candidates"))},
     set(), {"links"}),
])
async def test_what_was_not_read_and_where_it_stopped_are_said_beside_what_was_found(
    answers: dict[str, Any], unread: set[str], limits: set[str],
) -> None:
    reached = await _find(_Read(**answers), words="w", meaning=[1.0])
    assert reached.ways and (set(reached.unread), set(reached.limits)) == (unread, limits)


def test_a_row_is_not_given_where_one_on_its_way_could_not_be_opened_after_all() -> None:
    near, far = GraphEdge("a", "b", "draws_on"), GraphEdge("b", "c", "draws_on")
    reached = Reached(10, {"a": (), "b": (near,), "c": (near, far), "d": ()})
    opened = GraphReadResult("ok", tuple(map(_row, "acd")))
    assert [row.graph_id for row in _whole_ways(opened, reached).values] == ["a", "d"]


@pytest.mark.parametrize("where", ["named", "words", "meaning", "walk"])
async def test_where_nobody_can_say_what_may_be_shown_nothing_is_answered(where: str) -> None:
    with pytest.raises(Unsettled):
        await _find(_Read(**{"words": ["w"], where: CLOSED}), words="w", ids=("a",), meaning=[1.0])
