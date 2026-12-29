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
    WHOLE_UNIT,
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


async def _slowed(home):
    """A wake that does not have its whole time."""
    soon = asyncio.get_running_loop().time() + 6
    return await _wake(home, scope=replace(WHOLE_UNIT, read_deadline=soon))


def _at(monkeypatch, part: str, before=None, does: str | None = None) -> list[str]:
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
    begun = _at(monkeypatch, part, **breaks)
    result = await _slowed(home)
    assert result.cause == f"{part}_{how}" and result.status == "partial"
    assert result.shown & FOUND == FOUND - LOST[part]
    assert whole.shown - result.shown <= LOST[part] | {f"{key}-message" for key in LOST[part]}
    assert result.agenda_stimuli == whole.agenda_stimuli and tuple(begun) == PARTS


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
    home, before, part, lost, does, how,
):
    await _each_found_by_one(home)
    with _in_a_question(home, does, before=before):
        result = await _slowed(home)
    assert result.cause == f"{part}_{how}" and result.shown & FOUND == FOUND - lost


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


async def test_time_that_runs_out_in_a_later_search_keeps_what_the_first_found(home):
    await home.exchange("also-now", "ferry pier", at=AT - timedelta(hours=1))
    await _each_found_by_one(home)
    soon = replace(WHOLE_UNIT, read_deadline=asyncio.get_running_loop().time() + 6)
    with _in_a_question(home, "SELECT pg_sleep(60)", after=1):
        result = await _wake(home, _message("now"), _message("also-now"), scope=soon)
    assert result.cause == "meaning_time" and "alike" in result.shown
