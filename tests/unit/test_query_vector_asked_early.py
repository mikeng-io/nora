"""The question's vector is made while the graph is read, and never outlives the read."""

import asyncio
import gc
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.retrieval import (
    Candidates,
    FreshCandidates,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
)

AT = datetime(2026, 1, 1, tzinfo=UTC)
ROOM = ReadingRoom("signal", "room")
BOUNDS = RetrievalBounds(depth=0, fan_out=1, rows=5, since=AT, until=AT)
QUESTION = RetrievalAnchors(query=" where did we eat ")


class _Embedder:
    """Answers when `answer` is set; says when it was asked and whether it was cancelled."""

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.asked, self.answer = asyncio.Event(), asyncio.Event()
        self.fail, self.calls, self.cancelled = fail, [], False

    async def was_asked(self) -> None:
        async with asyncio.timeout(3):
            await self.asked.wait()

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        self.asked.set()
        try:
            await self.answer.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.fail is not None:
            raise self.fail
        return [1.0]


class _Graph:
    """The one session of a read: two reads at once fail it."""

    def __init__(self, embedder: _Embedder, *, claims=None, lexical=None, found=()) -> None:
        self._embedder, self._busy = embedder, False
        self._claims, self._lexical, self._found = claims, lexical, found
        self.vectors: list[list[float]] = []

    left_out = None

    async def _read(self, step=None):
        assert not self._busy, "two tasks read the session at once"
        self._busy = True
        try:
            await asyncio.sleep(0)
            if step is not None:
                await step()
        finally:
            self._busy = False

    async def claim_seeds(self, subjects):
        await self._read(self._claims)
        return Candidates()

    async def lexical(self, query):
        await self._read(self._lexical)
        return Candidates(self._found)

    async def vector(self, vector):
        await self._read()
        self.vectors.append(vector)
        return Candidates()

    async def recent_settled(self):
        return Candidates()

    async def recent_deeds(self):
        return Candidates()

    async def walk_frontier(self, frontier, seen):
        await self._read()
        return {}

    async def fresh_items(self, distances):
        return FreshCandidates(())

    async def load(self, distances, already_shown):
        await self._read()
        return ()


class _Reader:
    def __init__(self, graph: _Graph) -> None:
        self._graph = graph

    @asynccontextmanager
    async def open_retrieval(self, *_args, **_kwargs):
        yield self._graph


@pytest.fixture(autouse=True)
async def nothing_left_behind():
    """No task still runs afterwards, and none ended with a failure that nobody took."""
    loop, unhandled = asyncio.get_running_loop(), []
    gc.collect()  # A client an earlier test dropped starts a task to close itself when it is freed.
    before = asyncio.all_tasks()
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    yield
    gc.collect()  # A failure that nobody took is told when its task is freed.
    assert asyncio.all_tasks() <= before | {asyncio.current_task()}
    assert unhandled == []
    loop.set_exception_handler(None)


def _service(graph: _Graph, embedder: _Embedder | None) -> RetrievalService:
    return RetrievalService(_Reader(graph), embedder)


async def test_the_vector_is_asked_for_before_the_claims_and_words_are_read():
    embedder = _Embedder()

    async def lexical():
        embedder.answer.set()

    graph = _Graph(embedder, claims=embedder.was_asked, lexical=lexical)
    result = await _service(graph, embedder).retrieve(
        ROOM, QUESTION, BOUNDS, claim_subjects=("someone",))
    assert result.status == "nothing_found"
    assert embedder.calls == ["where did we eat"] and graph.vectors == [[1.0]]


async def test_a_read_that_fails_first_ends_the_request():
    embedder = _Embedder()

    async def lexical():
        await embedder.was_asked()
        raise RetrievalUnavailableError("search_scan_unavailable")

    result = await _service(_Graph(embedder, lexical=lexical), embedder).retrieve(
        ROOM, QUESTION, BOUNDS)
    assert (result.status, result.cause) == ("unavailable", "search_scan_unavailable")
    assert embedder.cancelled


async def test_a_request_that_failed_before_a_failed_read_leaves_no_loose_failure():
    embedder = _Embedder(fail=OSError("down"))
    embedder.answer.set()

    async def lexical():
        await embedder.was_asked()
        await asyncio.sleep(0)
        raise RetrievalUnavailableError("search_scan_unavailable")

    result = await _service(_Graph(embedder, lexical=lexical), embedder).retrieve(
        ROOM, QUESTION, BOUNDS)
    assert (result.status, result.cause) == ("unavailable", "search_scan_unavailable")


async def test_a_cancelled_read_ends_the_request():
    embedder = _Embedder()
    read = asyncio.create_task(_service(_Graph(embedder), embedder).retrieve(
        ROOM, QUESTION, BOUNDS))
    await embedder.was_asked()
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read
    assert embedder.cancelled


@pytest.mark.parametrize(("found", "status"), (((), "unavailable"), (("row",), "partial")))
async def test_an_early_failure_is_still_told_as_a_failed_embedding(found, status):
    embedder = _Embedder(fail=OSError("down"))
    embedder.answer.set()
    result = await _service(_Graph(embedder, found=found), embedder).retrieve(
        ROOM, QUESTION, BOUNDS)
    assert (result.status, result.cause) == (status, "query_embedding_failed")


async def test_a_vector_that_is_there_does_not_take_the_time_kept_for_the_walk():
    embedder = _Embedder()
    embedder.answer.set()
    loop = asyncio.get_running_loop()
    graph = _Graph(embedder, found=("row",))
    service = _service(graph, embedder)
    async with service.asking(QUESTION.query, loop.time() + 60) as asked:
        await asked.vector
        late = type(asked)(asked.vector, loop.time() - 1)
        result = await service.retrieve(ROOM, QUESTION, BOUNDS, asked=late)
    assert (result.status, result.cause) == ("partial", "query_embedding_failed")
    assert graph.vectors == []


@pytest.mark.parametrize("query", ("", "   "))
async def test_no_question_asks_for_nothing(query):
    embedder = _Embedder()
    await _service(_Graph(embedder), embedder).retrieve(
        ROOM, RetrievalAnchors(query=query), BOUNDS, claim_subjects=("someone",))
    assert embedder.calls == []
