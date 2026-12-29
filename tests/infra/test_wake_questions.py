"""A wake asks memory with what woke it, by stored vectors and inside its own reading scope."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage, LiveRoom
from nora.domain.lineage import message as said_in
from nora.domain.media import MediaObject
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory import ActAuthority, WakeInput, act_pass, wire
from nora.memory.adapters.wake_questions import MAX_QUESTIONS, SqlWakeQuestions
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.testing.query_embedder import FakeQueryEmbedder, bag_of_words
from tests.infra.test_act_envelope import PASS
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    scenario,  # noqa: F401
    write_edge,
)

MODEL = "generated-model"
SEARCH = "exact_vector_shortlist"
WHOLE_UNIT = PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT)
EARLIER = AT - timedelta(days=30)
OVEN = "the oven door hangs loose again"


@pytest.fixture
async def home(scenario):
    """Ben in one room and May in another, whom nothing joins."""
    scenario.persons = replace(scenario.persons, by_person={
        PERSON: PersonRef(PERSON, "Ben"), OTHER: PersonRef(OTHER, "May")})
    await pointers(scenario)
    return scenario


async def _embed(scenario, *, without: str | None = None) -> None:
    """Give every row the vector of its text, as the worker would."""
    s = GRAPH_SEARCH.c
    async with scenario.engine.begin() as conn:
        for key, text in (await conn.execute(sa.select(s.graph_id, s.text))).all():
            if key != without:
                await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id == key).values(
                    embedding=bag_of_words(text), embedding_model=MODEL))


async def _wake(scenario, *stimuli: GraphStimulus, ceiling=None, scope=WHOLE_UNIT):
    """What a wake is shown, on Ben's message if on nothing else."""
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    embedder = FakeQueryEmbedder()
    assembler = wire.pass_assembler(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        embedder, MODEL)
    replayed = nullcontext() if ceiling is None else act_pass(ActAuthority(
        UNIT, pass_context=replace(PASS, unit=UNIT, room=None, ceiling=ceiling)))
    with replayed:
        result = await assembler.assemble(
            "wake", WakeInput(stimuli or (_message("now"),)), (), scope, NOW)
    assert embedder.calls == []
    return result


def _message(talk: str, room: str = ROOM, person: str = PERSON) -> GraphStimulus:
    return GraphStimulus(UNIT, "new_item", f"{talk}-message", AT, "messages", room, person)


async def _add(scenario, *came_in: str, rows: int, start=("start",), until: float | None = None):
    """A finished read from these rows, and the same with what is like what came in."""
    base = await scenario.service(model=MODEL).retrieve(
        READ, RetrievalAnchors(start), replace(BOUNDS, rows=rows))
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    questions = SqlWakeQuestions(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access), MODEL)
    return base, await questions.add_to(
        base, came_in, READ, frozenset(), None, NOW,
        asyncio.get_running_loop().time() + 10 if until is None else until)


def _keys(result) -> list[str]:
    return [row.graph_id for row in result.rows]


async def test_an_earlier_talk_about_the_same_thing_is_shown_without_a_link_to_it(home):
    await home.exchange("earlier", "the oven door was loose", room=OTHER_ROOM, person=OTHER,
                        at=EARLIER)
    await home.exchange("now", OVEN)
    await _embed(home)
    result = await _wake(home)
    related = next(b for b in result.blocks if b.name == "connected_records")
    assert "earlier" in result.shown and "the oven door was loose" in str(related.body)


@pytest.mark.parametrize("why", ["other unit", "private", "hidden", "forgotten"])
async def test_what_the_wake_may_not_read_is_not_found(home, why):
    if why == "other unit":
        await home.claim("closed", unit="another-unit", content={"text": OVEN})
    else:
        where = {"room": DM, "dm": True} if why == "private" else {"room": OTHER_ROOM}
        await home.exchange("closed", OVEN, person=OTHER, at=EARLIER, **where)
    await home.exchange("open", "an oven door", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    async with home.engine.begin() as conn:
        if why == "hidden":
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.graph_id == "closed-message").values(
                    hidden_at=int(AT.timestamp() * 1000)))
        if why == "forgotten":
            await conn.execute(sa.insert(REGISTRY).values(id="forget", unit=UNIT, kind="item"))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="forget", unit=UNIT, author=OTHER,
                targets=["closed", "closed-message"], delete_now=False, asserted_at=AT))
    await _embed(home)
    result = await _wake(home)
    assert "open" in result.shown
    assert not {"closed", "closed-message"} & result.shown


async def test_a_private_talk_asks_only_in_its_own_room(home):
    await home.exchange("secret", "a surprise party", room=DM, dm=True, person=OTHER)
    await home.exchange("shared", "a party", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await _embed(home)
    secret = _message("secret", DM, OTHER)
    assert "shared" not in (await _wake(home, secret)).shown
    private = PassScope(ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))), UNIT)
    assert "shared" in (await _wake(home, secret, scope=private)).shown


@pytest.mark.parametrize("why", ["not embedded yet", "another model", "folded anew"])
async def test_a_talk_without_its_own_vector_asks_nothing_and_the_wake_goes_on(home, why):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    await _embed(home, without="now" if why == "not embedded yet" else None)
    async with home.engine.begin() as conn:
        if why == "another model":
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.graph_id == "now").values(embedding_model="older-model"))
        if why == "folded anew":
            await conn.execute(sa.update(GRAPH_EXCHANGE).where(
                GRAPH_EXCHANGE.c.graph_id == "now").values(text="Ben: and the ferry is late"))
    result = await _wake(home)
    assert (result.status, result.cause) == ("partial", "question_without_vector")
    assert [s.graph_id for s in result.agenda_stimuli] == ["now-message"]
    assert {"now-message", "linked"} <= result.shown and "earlier" not in result.shown
    await _embed(home)
    assert "earlier" in (await _wake(home)).shown


async def test_a_replay_finds_only_what_was_there_at_its_clock(home):
    await home.exchange("before", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("after", OVEN, room=OTHER_ROOM, person=OTHER,
                        at=NOW - timedelta(minutes=5))
    await home.exchange("now", OVEN)
    await _embed(home)
    assert {"before", "after"} <= (await _wake(home)).shown
    replayed = await _wake(home, ceiling=NOW - timedelta(minutes=10))
    assert "before" in replayed.shown and "after" not in replayed.shown


async def _edit(conn, message: str, at) -> None:
    m = MESSAGES.c
    await conn.execute(sa.insert(MESSAGE_EDIT).from_select(
        ["message_id", "ts", "body", "exposure", "lineage"],
        sa.select(m.id, sa.literal(int(at.timestamp() * 1000)), sa.literal(OVEN), m.exposure,
                  m.lineage).where(m.graph_id == message)))


@pytest.mark.parametrize("change", ["went on", "was edited"])
async def test_a_talk_that_was_another_one_at_the_clock_does_not_ask_with_its_later_vector(
    home, change,
):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    later = NOW - timedelta(minutes=5)
    async with home.engine.begin() as conn:
        if change == "went on":
            await conn.execute(sa.update(GRAPH_EXCHANGE).where(
                GRAPH_EXCHANGE.c.graph_id == "now").values(asserted_at=later))
        else:
            await _edit(conn, "now-message", later)
    await _embed(home)
    assert "earlier" in (await _wake(home)).shown
    replayed = await _wake(home, ceiling=NOW - timedelta(minutes=10))
    assert replayed.status == "partial" and "earlier" not in replayed.shown
    assert "now-message" in replayed.shown


@pytest.mark.parametrize("later", ["reading", "nothing"])
async def test_a_picture_does_not_ask_at_a_clock_with_the_vector_of_a_later_reading(home, later):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    async with home.engine.begin() as conn:
        native = await visual_message(conn, "sent-with", at=AT, stimulus=None)
        await write_media_items(conn, native, (blob("sent-with"),))
        picture = await conn.scalar(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.table_name == "media_item"))
    store, sha = SqlMediaObjectStore(home.engine), blob("sent-with").sha256
    assert await store.save(obj=MediaObject(sha, "image/jpeg", 1, "inbound", "", created_at_ms=1))

    async def read(title):
        assert await store.comprehend(
            sha256=sha, title=title, description="", content="", model="fixture")
    await read("An oven door")
    clock = await home.now()
    if later == "reading":
        await read("A loose oven door")
    await _embed(home)
    seen = GraphStimulus(UNIT, "new_item", picture, AT, "media_item", ROOM, PERSON)
    assert "earlier" in (await _wake(home, seen)).shown
    replayed = await _wake(home, seen, ceiling=clock)
    assert ("earlier" in replayed.shown) is (later == "nothing")
    assert replayed.cause == ("question_without_vector" if later == "reading" else None)


@contextmanager
def _in_a_question(scenario, does: str, meanwhile=lambda: None, *, before=SEARCH):
    """Do this in the database before each such statement of a question."""
    def first(conn, cursor, statement, *_):
        if before in statement:
            meanwhile()
            conn.connection.cursor().execute(does)
    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", first)
    try:
        yield
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", first)


@pytest.mark.parametrize(("does", "before", "cause"), [
    ("SELECT pg_sleep(60)", SEARCH, "questions_time"),
    ("SELECT 1/0", SEARCH, "question_unread"),
    ("SELECT 1/0", "SELECT graph_search.embedding", "question_unread"),
    ("SELECT pg_sleep(60)", "alike AS", "questions_time"),
    ("SELECT 1/0", "alike AS", "question_unread"),
])
async def test_a_slow_or_failing_question_costs_the_wake_nothing_it_had(
    home, does, before, cause,
):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    without = await _wake(home)  # nothing has a vector yet
    assert without.cause == "question_without_vector" and "linked" in without.shown
    await _embed(home)
    assert (await _wake(home)).shown == without.shown | {"earlier", "earlier-message"}
    with _in_a_question(home, does, before=before):
        result = await _wake(home)
    assert (result.status, result.cause) == ("partial", cause)
    assert result.shown == without.shown
    assert result.agenda_stimuli == without.agenda_stimuli


async def test_a_wake_that_is_cancelled_in_a_question_ends(home):
    await home.exchange("now", OVEN)
    await _embed(home)
    asking = asyncio.Event()
    with _in_a_question(home, "SELECT pg_sleep(60)", asking.set):
        wake = asyncio.create_task(_wake(home))
        await asking.wait()
        wake.cancel()
        with pytest.raises(asyncio.CancelledError):
            await wake


async def test_time_that_runs_out_between_two_talks_keeps_what_the_first_found(home, monkeypatch):
    await home.entity("start")
    for number, text in enumerate(("oven door", "ferry pier")):
        await home.exchange(f"asks-{number}", text, at=AT - timedelta(hours=number))
    await home.claim("found", content={"text": "oven door"})
    await _embed(home)
    loop, searches = asyncio.get_running_loop(), []
    now = loop.time

    def later():
        searches.append(1)
        monkeypatch.setattr(loop, "time", lambda: now() + 8)
    with _in_a_question(home, "SELECT 1", later):
        base, result = await _add(
            home, "asks-0-message", "asks-1-message", rows=8, until=now() + 11.5)
    assert len(searches) == 1
    assert _keys(result)[:len(base.rows)] == _keys(base) and "found" in _keys(result)
    assert (result.status, result.cause) == ("partial", "questions_time")


@pytest.mark.parametrize("reads", [True, False])
async def test_a_post_asks_unless_its_person_has_turned_reading_off(home, reads):
    await home.social("post", PERSON)
    await home.claim("alike", content={"text": "Generated social item"})
    await _embed(home)
    if not reads:
        home.persons = replace(home.persons, _social_off=frozenset({PERSON}))
    post = GraphStimulus(UNIT, "new_item", "post", AT, "social_item", None, PERSON)
    assert ("alike" in (await _wake(home, post)).shown) is reads


async def test_what_came_in_and_what_is_shown_never_comes_back(home):
    await home.entity("start")
    await home.claim("shown", content={"text": OVEN})
    await write_edge(home, "shown", "start", "about")
    await home.claim("found", content={"text": OVEN})
    for talk in ("now", "also-now"):
        await home.exchange(talk, OVEN)
    async with home.engine.begin() as conn:
        native = await visual_message(conn, "sent-with", at=AT, stimulus=None)
        await write_media_items(conn, native, (blob("sent-with"),))
        picture = await conn.scalar(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.table_name == "media_item"))
    await _embed(home)
    base, result = await _add(home, "now-message", "also-now-message", picture, rows=40)
    assert _keys(base) == ["start", "shown"]
    assert len(set(_keys(result))) == len(result.rows) and "found" in _keys(result)
    assert not {"now", "also-now", "now-message", "also-now-message", picture} & set(_keys(result))


async def test_nothing_found_leaves_the_read_as_it_was(home):
    await home.entity("start")
    for turn in range(3):
        await home.claim(f"linked-{turn}")
        await write_edge(home, f"linked-{turn}", "start", "about")
    await home.exchange("now", OVEN)
    await _embed(home)
    async with home.engine.begin() as conn:  # nothing but the talk has a vector
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id != "now").values(embedding=None))
    base, result = await _add(home, "now-message", rows=4)
    assert len(base.rows) == 4 and result == base


async def test_what_is_found_takes_only_the_places_of_what_the_walk_reached_last(home):
    await home.entity("start")
    for turn in range(3):
        for ring, joined in (("near", "start"), ("far", f"near-{turn}")):
            await home.claim(f"{ring}-{turn}", content={"text": "harbour"})
            await write_edge(home, f"{ring}-{turn}", joined, "about")
    for turn in range(5):
        await home.claim(f"found-{turn}", content={"text": "oven door"})
    await home.exchange("now", "oven door")
    await _embed(home)

    def kinds(result):
        return Counter(key.partition("-")[0] for key in _keys(result))
    base, result = await _add(home, "now-message", rows=7)
    assert kinds(base) == {"start": 1, "near": 3, "far": 3}
    assert kinds(result) == {"start": 1, "near": 3, "found": 3}
    assert result.status == "partial" and {"rows", "depth"} <= set(result.limits)
    base, result = await _add(home, "now-message", rows=10)
    assert kinds(result) == {"start": 1, "near": 3, "far": 2, "found": 4}
    base, result = await _add(home, "now-message", rows=1)
    assert _keys(base) == ["start"] and result == base


async def test_nothing_is_asked_without_a_free_place_or_without_anything_that_came_in(home):
    await home.entity("start")
    await home.exchange("now", OVEN)
    await _embed(home, without="now")  # asking with it would be told
    base, result = await _add(home, "now-message", rows=1)
    assert result == base
    base, result = await _add(home, rows=9, until=0)  # as would be a read without time
    assert result == base


async def test_talks_take_turns_and_lose_none_to_rows_that_are_shown(home):
    await home.entity("start")
    for turn in range(3):
        await home.claim(f"shown-{turn}", content={"text": "oven door"})
        await write_edge(home, f"shown-{turn}", "start", "about")
        await home.claim(f"oven-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"ferry-{turn}", content={"text": f"ferry pier {turn}"})
    for number, text in enumerate(("oven door", "ferry pier")):
        await home.exchange(f"asks-{number}", text, at=AT - timedelta(hours=number))
    await _embed(home)
    _, result = await _add(home, "asks-0-message", "asks-1-message", rows=9)
    found = [key.partition("-")[0] for key in _keys(result) if key.startswith(("oven", "ferry"))]
    assert sorted(found) == ["ferry", "ferry", "oven", "oven"]


async def _name(home, talk: str, thing: str, room: str = ROOM) -> None:
    """Join the talk to its group's own entry of the thing, as the naming before a wake does."""
    limits = {"origin_room": f"signal:{room}", "lineage": Lineage.of(
        {ROW: (said_in(f"signal:{room}"),)}).to_json()}
    async with home.engine.connect() as conn:
        held = await conn.scalar(sa.select(REGISTRY.c.id).where(REGISTRY.c.id == f"{room}-{thing}"))
    if held is None:
        await home.entity(f"{room}-{thing}", name=thing, basis="inferred", reasoning="told",
                          confidence="high", **limits)
    await write_edge(home, talk, f"{room}-{thing}", "about", **limits)


async def test_a_talk_with_nothing_but_a_thing_in_common_is_shown(home):
    await home.exchange("earlier", "it was closed", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    await _embed(home, without="earlier")
    assert "earlier" not in (await _wake(home)).shown
    await _name(home, "earlier", "Cedar Hall", OTHER_ROOM)
    await _name(home, "now", "cedar hall")
    result = await _wake(home)
    related = next(b for b in result.blocks if b.name == "connected_records")
    assert "earlier" in result.shown and "it was closed" in str(related.body)
    # It asks so without a vector of its own as well, and that it had none is told.
    await _embed(home)
    async with home.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).values(embedding=None))
    result = await _wake(home)
    assert "earlier" in result.shown and result.cause == "question_without_vector"


async def test_what_another_group_named_is_not_shown_in_a_private_wake(home):
    await home.exchange("earlier", "it was closed", at=EARLIER)
    await home.exchange("secret", "a surprise party", room=DM, dm=True, person=OTHER)
    await _name(home, "earlier", "Cedar Hall")
    await _name(home, "secret", "Cedar Hall", DM)
    private = PassScope(ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))), UNIT)
    assert "earlier" not in (await _wake(home, _message("secret", DM, OTHER), scope=private)).shown
    # Nor does the wake of the whole unit learn what the private chat named.
    await home.exchange("now", OVEN)
    await _name(home, "now", "Cedar Hall")
    shown = (await _wake(home)).shown
    assert "earlier" in shown and "secret" not in shown


async def test_what_is_alike_and_what_names_the_same_take_turns(home):
    await home.entity("start")
    await home.exchange("now", "oven door")
    await _name(home, "now", "Cedar Hall")
    for turn in range(5):
        await home.claim(f"alike-{turn}", content={"text": "oven door"})
        await home.exchange(f"named-{turn}", "it was closed", at=EARLIER + timedelta(days=turn))
        await _name(home, f"named-{turn}", "Cedar Hall")
    await _embed(home)
    _, result = await _add(home, "now-message", rows=9)
    found = [key for key in _keys(result) if key.startswith(("alike", "named"))]
    assert Counter(key.partition("-")[0] for key in found) == {"alike": 2, "named": 2}
    assert {"named-4", "named-3"} < set(found)  # the newest


async def test_of_too_many_talks_the_newest_ask_and_that_is_told(home):
    await home.entity("start")
    for hour in range(MAX_QUESTIONS + 1):
        await home.exchange(f"talk-{hour}", OVEN, at=AT - timedelta(hours=hour))
    await _embed(home, without=f"talk-{MAX_QUESTIONS}")
    keys = [f"talk-{hour}-message" for hour in reversed(range(MAX_QUESTIONS + 1))]
    _, result = await _add(home, *keys, rows=8)
    assert result.cause == "question_unread"  # and not that the oldest has no vector
    _, result = await _add(home, *keys[1:], rows=8)
    assert result.cause is None


async def test_a_message_in_no_talk_asks_nothing_and_that_is_told(home):
    await home.entity("start")
    await home.item("now-message", OVEN)
    await home.claim("alike", content={"text": OVEN})
    await _embed(home)
    base, result = await _add(home, "now-message", rows=8)
    assert (_keys(result), result.cause) == (_keys(base), "question_unread")
