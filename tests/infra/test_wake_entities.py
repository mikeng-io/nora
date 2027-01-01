"""The entities near to what came in: what is shown of them, as they stand, and what is not."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ACQUAINTANCE, ROW, Lineage, LineageEntry, message
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_entities import nearest_entities, versions_of
from nora.memory.adapters.wake_questions import MAX_ENTITIES, NOTES_OF_EACH, WITH_NOTES
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.testing.query_embedder import DIMENSIONS
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import (  # noqa: F401
    AT,
    BOUNDS,
    DM,
    ROOM,
    scenario,
    write_edge,
)
from tests.infra.test_wake_questions import (
    HARBOUR,
    MODEL,
    OVEN,
    WHOLE_UNIT,
    _add,
    _embed,
    _entities,
    _note,
    _said_in,
    _wake,
    home,  # noqa: F401
)


@pytest.mark.beside_closed_rows(
    "query_engine_entities.nearest_entities",
    "query_engine_entities.notes_about",
    "query_engine_matches.claim_seeds",
    "query_engine_matches.exchange_rows",
)
async def test_a_few_entities_near_to_what_came_in_are_shown_with_their_newest_notes(home):
    await home.entity("oven", name="the <oven>", aliases=["焗爐"])
    await _note(home, "secret", about=("oven",), text="a surprise", asserted_at=NOW,
                **_said_in(DM))
    for turn in range(4):
        await _note(home, f"note-{turn}", about=("oven", "person-here", "room-here"),
                    text=f"oven <fact {turn}>", asserted_at=AT + timedelta(minutes=turn))
    await home.entity("hidden", name="oven door", **_said_in(DM))
    await home.entity("tom", name="oven Tom", lineage=Lineage.of({ROW: [
        message(f"signal:{ROOM}"), LineageEntry(ACQUAINTANCE, "generated-one")]}).to_json())
    await home.exchange("now", OVEN)
    await _embed(home)
    result = await _wake(home)
    line = _entities(result)
    assert line.endswith("the &lt;oven&gt; is also called 焗爐. "
                         "Its newest notes: Do not share. “oven &lt;fact 3&gt;” "
                         "Do not share. “oven &lt;fact 2&gt;” Do not share. “oven &lt;fact 1&gt;”")
    assert "\n" not in line and "oven" in result.shown  # so a note may name it
    for turn in range(MAX_ENTITIES + 3):
        await home.entity(f"more-{turn}", name=f"oven {turn}")
    await _embed(home)
    lines = _entities(await _wake(home)).split("\n")
    assert len(lines) == MAX_ENTITIES and "more-" not in lines[0]


async def test_only_the_nearest_entities_name_their_notes(home):
    await home.entity("start")
    for turn in range(WITH_NOTES + 1):
        await home.entity(f"thing-{turn}", name="oven door" + " and more" * turn)
        await _note(home, f"note-{turn}", about=(f"thing-{turn}",), text="Friday")
    await home.exchange("now", "oven door")
    await _embed(home, *(f"note-{turn}" for turn in range(WITH_NOTES + 1)))
    _, result = await _add(home, "now-message", rows=30)
    things = [(row.graph_id, tuple(note.content["text"] for note in notes))
              for row, notes in result.entities if row.graph_id != "start"]
    assert things == [(f"thing-{turn}", ("Friday",) if turn < WITH_NOTES else ())
                      for turn in range(WITH_NOTES + 1)]


async def _crowded(home) -> None:
    """More that means the same as what came in than a search of everything brings."""
    # What is called the harbour is at a likeness of 0.3 to it.
    for turn in range(20):
        await _note(home, f"near-{turn}")
    await home.exchange("now", OVEN)
    s = GRAPH_SEARCH.c
    async with home.engine.begin() as conn:
        for rows, start in ((s.text != HARBOUR, [1.0, 0.0]), (s.text == HARBOUR, [0.3, 0.954])):
            await conn.execute(sa.update(GRAPH_SEARCH).where(rows).values(
                embedding=start + [0.0] * (DIMENSIONS - 2), embedding_model=MODEL))


async def _things(home, **how) -> list[str]:
    _, result = await _add(home, "now-message", rows=8, **how)
    return [row.graph_id for row, _ in result.entities]


async def test_an_entity_is_shown_though_many_notes_lie_nearer_than_its_name(home):
    await home.entity("start")
    await home.entity("far", name=HARBOUR)
    await home.entity("old", name=HARBOUR, asserted_at=BOUNDS.since - timedelta(days=90))
    await home.entity("hidden", name="oven", **_said_in(DM))
    await _crowded(home)
    found = await _things(home)
    assert {"far", "old"} <= set(found) and "hidden" not in found


async def test_an_entity_first_seen_after_the_clock_is_not_shown_at_it(home):
    await home.entity("start")
    clock = NOW - timedelta(minutes=10)
    await home.entity("known", name=HARBOUR)
    await home.entity("later", name=HARBOUR, asserted_at=NOW - timedelta(minutes=5))
    await _crowded(home)
    assert {"known", "later"} <= set(await _things(home))
    replayed = await _things(home, ceiling=clock)
    assert "known" in replayed and "later" not in replayed


async def test_people_rooms_the_unit_and_nora_take_no_place_of_a_thing(home):
    await home.entity("start")
    for turn in range(MAX_ENTITIES + 1):
        await home.entity(f"tom-{turn}", name=OVEN, lineage=Lineage.of({ROW: [
            message(f"signal:{ROOM}"), LineageEntry(ACQUAINTANCE, f"generated-{turn}")]}).to_json())
    for turn in range(MAX_ENTITIES + 1):
        await home.entity(f"room-{turn}", name=OVEN, pointer_kind="room",
                          pointer_ref=f"generated-{turn}")
    await home.entity("thing", name=HARBOUR)
    await _crowded(home)
    found = await _things(home, room=WHOLE_UNIT.room)  # which may know of all of them
    assert "thing" in found and not [key for key in found if key.startswith(("tom", "room"))]


def _reading(home, time: GraphReadTime):
    access = IdentityAccess(file_persons=home.persons, file_policy=home.policy)
    engine = SqlGraphQueryEngine(
        home.engine, access, LineagePolicy.from_policy(home.policy, access=access))
    return engine.open_audience(
        WHOLE_UNIT.room, frozenset(), time, GraphReadBudget(9, 9, 99, 9, 5))


async def _over(home, how: str) -> None:
    """The entity `was` is over since: named anew, taken in by another, or retired."""
    later = {"asserted_at": NOW - timedelta(minutes=5)}
    if how == "merged":
        await home.entity("is", name="the harbour", **later)
        await write_edge(home, "was", "is", "merged_into", **_said_in(ROOM), **later)
    elif how == "retired":
        await home.entity("is", name="the oven", replaces="was", state="retired", **later)
    else:
        await home.entity("between", name="the oven", replaces="was", **later)
        await home.entity("is", name="the big oven", replaces="between", **later)


@pytest.mark.parametrize("how", ["renamed", "merged", "retired"])
@pytest.mark.parametrize("found", ["by its name", "through a note"])
async def test_an_entity_that_is_over_is_shown_as_what_it_is_now_with_the_notes_of_before(
    home, how, found,
):
    named = {"asserted_at": BOUNDS.since - timedelta(days=400)}  # its own search alone finds it
    await home.entity("was", name="an oven" if found == "by its name" else "it", **named)
    await _note(home, "note", about=("was",), text=OVEN if found != "by its name" else "Friday")
    await home.exchange("now", OVEN)
    clock = NOW - timedelta(minutes=10)
    await _over(home, how)
    await _embed(home, *(("note",) if found == "by its name" else ("was", "between", "is")))
    result, replayed = await _wake(home), await _wake(home, ceiling=clock)
    assert (result.cause, replayed.cause) == (None, None)  # each part of them was read
    text = OVEN if found != "by its name" else "Friday"
    if how == "retired":
        assert not {"was", "is"} & result.shown and "[was]" not in _entities(result)
    else:
        assert "is" in result.shown and not {"was", "between"} & result.shown
        assert _entities(result).count(f"“{text}”") == 1 and "[was]" not in _entities(result)
    assert "was" in replayed.shown and not {"between", "is"} & replayed.shown
    assert f"“{text}”" in _entities(replayed)


@pytest.mark.parametrize("told", [ROOM, DM])
async def test_a_merge_its_readers_may_not_know_joins_no_notes(home, told):
    for key in ("was", "is"):
        await home.entity(key)
    await write_edge(home, "was", "is", "merged_into", **_said_in(told))
    async with _reading(home, GraphReadTime(NOW)) as read:
        versions, whole = await versions_of(read, ("is",))
    assert versions == {"is": ["is", "was"] if told == ROOM else ["is"]} and whole


async def test_an_entity_replaced_too_often_to_follow_is_told(home, monkeypatch):
    follow_at_most(monkeypatch, 8)
    await home.entity("v-0", name="an oven")
    for turn in range(10):
        await home.entity(f"v-{turn + 1}", name="an oven", replaces=f"v-{turn}")
    await home.exchange("now", OVEN)
    await _embed(home)
    result = await _wake(home)
    assert result.cause is not None and "v-10" in result.shown
    assert not {f"v-{turn}" for turn in range(10)} & result.shown


@pytest.mark.parametrize(("before", "whole"), [(8, True), (9, False)])
async def test_as_many_versions_as_are_followed_are_all_of_them(
    home, before, whole, monkeypatch,
):
    follow_at_most(monkeypatch, 8)
    await home.entity("v-0")
    for turn in range(before):
        await home.entity(f"v-{turn + 1}", replaces=f"v-{turn}")
    async with _reading(home, GraphReadTime(NOW)) as read:
        versions, told_whole = await versions_of(read, (f"v-{before}",))
    assert len(versions[f"v-{before}"]) == 9 and told_whole is whole


async def test_notes_that_are_over_take_no_place_of_one_that_holds(home):
    await home.entity("oven", name="an oven")
    await _note(home, "holds", about=("oven",), text="Friday")
    clock = NOW - timedelta(minutes=10)
    for turn in range(NOTES_OF_EACH):
        await _note(home, f"over-{turn}", about=("oven",), text=f"over {turn}",
                    asserted_at=AT + timedelta(minutes=1), valid_from=AT,
                    valid_to=clock + timedelta(minutes=1))
    await home.exchange("now", OVEN)
    await _embed(home, "holds", *(f"over-{turn}" for turn in range(NOTES_OF_EACH)))
    names = _entities(await _wake(home))
    assert "“Friday”" in names and "“over" not in names
    replayed = _entities(await _wake(home, ceiling=clock))  # they held then
    assert replayed.count("“over") == NOTES_OF_EACH and "Friday" not in replayed


async def test_a_replay_names_no_note_by_a_later_link(home):
    await home.entity("oven", name="an oven")
    await _note(home, "note", text="Friday")
    await write_edge(home, "note", "oven", "about", asserted_at=NOW - timedelta(minutes=5))
    await home.exchange("now", OVEN)
    await _embed(home, "note")
    assert "“Friday”" in _entities(await _wake(home))
    replayed = await _wake(home, ceiling=NOW - timedelta(minutes=10))
    assert "[oven]" in _entities(replayed) and "Friday" not in _entities(replayed)


async def test_a_look_into_the_past_is_refused_and_not_answered_from_today(home):
    async with _reading(home, GraphReadTime(NOW, None, NOW)) as read:
        with pytest.raises(RetrievalUnavailableError, match="history_search_index_unavailable"):
            await nearest_entities(read, [0.0] * DIMENSIONS, MODEL, 9)
