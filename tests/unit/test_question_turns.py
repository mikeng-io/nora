"""Which rows of a wake ask, and how what several of them found takes its places by turns."""

from contextlib import nullcontext
from datetime import UTC, datetime

from nora.memory.adapters.wake_questions import wake_questions
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.query_engine import GraphReadResult, GraphRow, GraphStop
from nora.memory.domain.retrieval import (
    Candidates,
    FreshCandidates,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    WakeQuestions,
)

AT = datetime(2026, 11, 1, 12, tzinfo=UTC)


class _Graph:
    """A graph with one anchor, whose questions find these rows; it keeps what is loaded."""

    left_out = None

    def __init__(self, found: dict[str, tuple[str, ...]], own: frozenset[str]) -> None:
        self.found, self.own, self.loaded = found, own, []

    async def resolve_exact_seeds(self, ids):
        return Candidates(ids)

    async def walk_frontier(self, frontier, seen):
        return {}

    async def fresh_items(self, distances):
        return FreshCandidates()

    async def questions(self, came_in):
        return WakeQuestions(tuple(self.found), self.own)

    async def alike(self, graph_id):
        return Candidates(self.found[graph_id])

    def until(self, part):
        return 0.0

    def aside(self, until):
        return nullcontext()

    async def load(self, distances, already_shown):
        self.loaded.append(tuple(distances))
        return ()


class _Reader:
    def __init__(self, graph: _Graph) -> None:
        self.graph = graph

    def open_retrieval(self, *_, **__):
        return nullcontext(self.graph)


async def _found(rows: int, own=(), **found: tuple[str, ...]) -> tuple[str, ...]:
    graph = _Graph(found, frozenset(own))
    came_in = (GraphRow("unit", "message", "item", "messages", "live", AT),)
    await RetrievalService(_Reader(graph), None).retrieve(
        ReadingRoom("signal", "room"), RetrievalAnchors(("anchor",), came_in=came_in),
        RetrievalBounds(1, 1, rows, AT, AT))
    base, *asked = graph.loaded
    assert base == ("anchor",)
    return asked[0] if asked else ()


async def test_a_question_loses_no_turn_to_rows_that_are_no_answer():
    found = await _found(
        9, own=("own-1", "own-2"), oven=("own-1", "anchor", "own-2", "oven-1", "oven-2"),
        ferry=("ferry-1", "ferry-2", "ferry-3", "ferry-4"))
    assert found == ("oven-1", "ferry-1", "oven-2", "ferry-2")


async def test_the_longer_list_takes_the_places_the_shorter_one_leaves():
    found = await _found(9, oven=("oven-1",), empty=(), ferry=("ferry-1", "ferry-2", "ferry-3"))
    assert found == ("oven-1", "ferry-1", "ferry-2", "ferry-3")


async def test_pictures_whose_messages_could_not_all_be_read_do_not_ask():
    class Read:
        async def message_keys(self, ids):
            return GraphReadResult("partial", (), GraphStop("range", "candidates"))
    picture, post = (GraphRow("unit", source, "item", source, "live", AT, image={"message_id": 1})
                     for source in ("media_item", "social_item"))
    asked = await wake_questions(Read(), (picture, post))
    assert (asked.asking, asked.cause) == (("social_item",), "question_unread")
