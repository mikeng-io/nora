"""Each part of what a wake asks stands by itself: slow, failing or without a connection, it loses
only what it would have found, and says so."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST, REGISTRY
from nora.memory.adapters import wake_questions
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.wake_questions import SqlWakeQuestions
from nora.memory.domain.query_engine import GraphReadResult
from tests.infra.test_retrieval_scope import AT, OTHER, OTHER_ROOM, UNIT, scenario  # noqa: F401
from tests.infra.test_search_by_words import _everyday
from tests.infra.test_wake_questions import (
    EARLIER,
    OVEN,
    STOVE,
    _embed,
    _in_a_question,
    _message,
    _note,
    _wake,
    home,  # noqa: F401
)

PARTS = tuple(wake_questions._PARTS)
FOUND = {"alike", "worded", "note", "led-to", "entity", "old"}
#: What is found by one part alone, and what is lost with the parts that carry the others' finds.
LOST = {
    "questions": FOUND, "meaning": {"alike"}, "words": {"worded"}, "notes": {"led-to"},
    "records": {"alike", "worded", "note", "led-to"}, "nearest_entities": {"old"},
    "entities": {"entity", "old"},
}


async def _each_found_by_one(home) -> None:
    await _everyday(home, 9)
    await home.exchange("alike", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("worded", "an oven", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("led-to", "Friday", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await _note(home, "note", "led-to-message")
    await home.entity("entity", name=OVEN)
    await home.entity("old", name="harbour", asserted_at=AT - timedelta(days=400))
    await home.exchange("now", OVEN)
    chatter = (f"talk:day-{turn}" for turn in range(9))
    await _embed(home, "worded", "led-to", *chatter, alike="alike")


class _Clock:
    """The time of the event loop, which passes only where a test says so: however busy the machine
    is, no part runs out of time by itself."""

    def __init__(self, monkeypatch) -> None:
        loop, add_to = asyncio.get_running_loop(), SqlWakeQuestions.add_to
        self.now = self.start = self.until = loop.time()

        async def adds(*asked, until):
            self.start, self.until = self.now, until
            return await add_to(*asked, until=until)
        monkeypatch.setattr(loop, "time", lambda: self.now)
        monkeypatch.setattr(SqlWakeQuestions, "add_to", adds)

    def ends(self, part: str) -> None:
        """All the time that `part` has is over, by enough for a clock that has run for months."""
        self.passes(wake_questions._PARTS[part])
        self.now += 1e-3

    def passes(self, share: float) -> None:
        """This much of the time of all parts is over."""
        self.now = self.start + share * (self.until - self.start)


def _at(
    monkeypatch, part: str, before=None, does: str | None = None, meanwhile=lambda: None,
) -> list[str]:
    """Do this as `part` opens its read, and give the parts that have opened one, in order."""
    opens, begun, held = SqlGraphQueryEngine.open_audience, [], []

    @asynccontextmanager
    async def opened(engine, *asked):
        assert held == [], "a part holds its connection while another one runs"
        begun.append(PARTS[len(begun)])
        mine = begun[-1] == part
        if mine and before is not None:
            await before()
        async with opens(engine, *asked) as read:
            held.append(part)
            try:
                if mine and does is not None:
                    meanwhile()
                    await read._conn.execute(sa.text(does))
                yield read
            finally:
                held.clear()
    add_to = SqlWakeQuestions.add_to

    async def adds(*asked, **how):
        monkeypatch.setattr(SqlGraphQueryEngine, "open_audience", opened)
        return await add_to(*asked, **how)
    monkeypatch.setattr(SqlWakeQuestions, "add_to", adds)
    return begun


async def _no_connection() -> None:
    raise sa.exc.TimeoutError("generated: no connection is free")


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize(("breaks", "how"), [
    ({"does": "SELECT pg_sleep(60)"}, "time"), ({"does": "SELECT 1/0"}, "unread"),
    ({"before": _no_connection}, "unread"),
])
async def test_a_part_that_is_slow_or_fails_loses_only_what_it_alone_finds(
    home, monkeypatch, part, breaks, how,
):
    await _each_found_by_one(home)
    whole = await _wake(home)
    assert whole.shown >= FOUND and whole.cause is None
    clock = _Clock(monkeypatch)
    begun = _at(monkeypatch, part, **breaks, meanwhile=lambda: how == "time" and clock.ends(part))
    result = await _wake(home)
    assert result.cause == f"{part}_{how}" and result.status == "partial"
    assert result.shown & FOUND == FOUND - LOST[part]
    assert whole.shown - result.shown <= LOST[part] | {f"{key}-message" for key in LOST[part]}
    assert result.agenda_stimuli == whole.agenda_stimuli and tuple(begun) == PARTS


async def test_a_first_part_that_is_held_up_for_long_costs_the_others_nothing(home, monkeypatch):
    await _each_found_by_one(home)
    clock = _Clock(monkeypatch)
    _at(monkeypatch, "questions", does="SELECT 1", meanwhile=lambda: clock.passes(0.45))
    result = await _wake(home)
    assert result.cause is None and result.shown >= FOUND


@pytest.mark.parametrize(("before", "part", "lost"), [
    ("SELECT graph_search.embedding", "questions", {"alike", "old"}),
    ("exact_vector_shortlist", "meaning", {"alike"}),
    ("word_ranks", "words", {"worded"}),
    ("'cites', 'about'", "notes", {"led-to"}),
    ("entity.pointer_kind IS NULL", "nearest_entities", {"old"}),
    ("entity.replaces IS NOT NULL", "entities", set()),
])
@pytest.mark.parametrize(("does", "how"), [("SELECT pg_sleep(60)", "time"),
                                           ("SELECT 1/0", "unread")])
async def test_a_statement_that_is_slow_or_fails_costs_its_own_part_alone(
    home, monkeypatch, before, part, lost, does, how,
):
    await _each_found_by_one(home)
    clock = _Clock(monkeypatch)
    with _in_a_question(home, does, lambda: how == "time" and clock.ends(part), before=before):
        result = await _wake(home)
    assert result.cause == f"{part}_{how}" and result.shown & FOUND == FOUND - lost


async def test_each_part_that_loses_something_is_told_beside_what_the_walk_left_out(
    home, monkeypatch,
):
    await _each_found_by_one(home)
    add_to = SqlWakeQuestions.add_to

    async def adds(service, base, *asked, **how):
        return await add_to(service, replace(base, cause="edges_limit"), *asked, **how)
    monkeypatch.setattr(SqlWakeQuestions, "add_to", adds)
    clock = _Clock(monkeypatch)
    _at(monkeypatch, "records", does="SELECT 1/0")
    with _in_a_question(home, "SELECT pg_sleep(60)", lambda: clock.ends("meaning"),
                        before="exact_vector_shortlist"):
        result = await _wake(home)
    assert result.shown & FOUND == {"entity", "old"}
    assert result.cause == "edges_limit, meaning_time, records_unread"


@pytest.mark.parametrize(("part", "read", "after", "lost"), [
    ("questions", "open_rows", 0, FOUND), ("questions", "open_rows", 1, {"worded"}),
    ("meaning", "vector", 0, {"alike"}), ("words", "lexical", 0, {"worded"}),
    ("notes", "edge_batch", 0, {"led-to"}), ("records", "resolve_rows", 0, LOST["records"]),
    ("entities", "resolve_rows", 0, {"entity", "old"}),
    ("entities", "open_rows", 2, set()),  # of what the notes are called
    ("entities", "resolve_rows", 1, set()),
])
async def test_a_read_that_answers_that_it_could_not_is_told(
    home, monkeypatch, part, read, after, lost,
):
    await _each_found_by_one(home)
    await _note(home, "fact", about=("entity",), text="Friday")
    assert "“Friday”" in _block(await _wake(home))
    begun, works, calls = _at(monkeypatch, part), getattr(SqlGraphRead, read), []

    async def answers(self, *asked, **how):
        if not begun or begun[-1] != part or (calls.append(1) or len(calls) != after + 1):
            return await works(self, *asked, **how)
        unread = GraphReadResult("unavailable", cause="statement_failed")
        return (unread, {}) if read == "edge_batch" else unread
    monkeypatch.setattr(SqlGraphRead, read, answers)
    result = await _wake(home)
    assert result.cause == f"{part}_unread" and result.shown & FOUND == FOUND - lost
    assert ("“Friday”" in _block(result)) is (part != "entities" and lost != FOUND)


def _block(result) -> str:
    return next(block for block in result.blocks if block.name == "entities").render()


@pytest.mark.parametrize("part", ["questions", "entities"])
async def test_that_nothing_is_near_is_said_only_where_it_was_looked_for(home, monkeypatch, part):
    await home.exchange("now", OVEN)
    await _embed(home)
    assert 'status="empty"' in _block(await _wake(home))
    _at(monkeypatch, part, does="SELECT 1/0")
    assert 'status="unavailable"' in _block(await _wake(home))


async def test_what_changes_while_a_wake_asks_is_shown_as_it_stands_at_the_end(home, monkeypatch):
    await _each_found_by_one(home)

    async def changes():
        await home.entity("entity-now", name="the new oven", replaces="entity")
        async with home.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(id="forget", unit=UNIT, kind="item"))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="forget", unit=UNIT, author=OTHER,
                targets=["worded", "worded-message"], delete_now=False, asserted_at=AT))
    _at(monkeypatch, "records", before=changes)
    result = await _wake(home)
    assert result.shown & {*FOUND, "entity-now"} == FOUND - {"worded", "entity"} | {"entity-now"}
    assert result.cause is None


async def test_time_that_runs_out_in_a_later_search_keeps_what_the_first_found(home, monkeypatch):
    await home.exchange("also-now", "ferry pier", at=AT - timedelta(hours=1))
    await _each_found_by_one(home)
    clock = _Clock(monkeypatch)
    with _in_a_question(home, "SELECT pg_sleep(60)", lambda: clock.ends("meaning"), after=1):
        result = await _wake(home, _message("now"), _message("also-now"))
    assert result.cause == "meaning_time" and "alike" in result.shown
