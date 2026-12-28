"""A wake asks memory with what woke it, by stored vectors and inside its own reading scope."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory import ActAuthority, WakeInput, act_pass, wire
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.adapters.wake_questions import MAX_QUESTIONS
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.retrieval import (
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
    WakeQuestions,
)
from nora.testing.query_embedder import FakeQueryEmbedder, bag_of_words
from tests.infra.test_act_envelope import PASS
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers, reader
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


async def _wake(scenario, *stimuli: GraphStimulus, ceiling=None):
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
            "wake", WakeInput(stimuli or (_message("now"),)), (), WHOLE_UNIT, NOW)
    assert embedder.calls == []
    return result


def _message(talk: str, room: str = ROOM, person: str = PERSON) -> GraphStimulus:
    return GraphStimulus(UNIT, "new_item", f"{talk}-message", AT, "messages", room, person)


async def _questions(scenario, *stimuli: GraphStimulus, scope=WHOLE_UNIT):
    """What of a wake asks, and what is no answer to it."""
    seeds = await reader(scenario).build(declaration("wake"), WakeInput(stimuli), scope, NOW)
    assert (seeds.cause, seeds.partial) == (None, None)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    store = SqlRetrieval(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access), MODEL)
    async with store.open_retrieval(scope.room, frozenset(), None, BOUNDS, NOW) as graph:
        return await graph.questions(seeds.anchors.came_in)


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
    await home.exchange("secret", "a surprise party for the captain", room=DM, dm=True,
                        person=OTHER)
    await home.exchange("now", OVEN)
    secret = _message("secret", DM, OTHER)
    shared = await _questions(home, _message("now"), secret)
    assert shared.asking == ("now",) and "secret" not in shared.own
    private = PassScope(ReadingRoom("signal", DM), UNIT)
    assert (await _questions(home, secret, scope=private)).asking == ("secret",)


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


async def test_a_row_asks_only_as_it_stands_at_the_clock(home):
    await home.exchange("now", OVEN, at=EARLIER)
    async with home.engine.begin() as conn:
        await _edit(conn, "now-message", NOW)
    await _embed(home)
    access = IdentityAccess(file_persons=home.persons, file_policy=home.policy)
    store = SqlRetrieval(
        home.engine, access, LineagePolicy.from_policy(home.policy, access=access), MODEL)
    for at, may_ask in ((NOW, True), (NOW - timedelta(minutes=5), False)):
        async with store.open_retrieval(
                READ, frozenset(), None, replace(BOUNDS, ceiling=at), NOW) as graph:
            with nullcontext() if may_ask else pytest.raises(RetrievalUnavailableError):
                assert "now" in (await graph.alike("now")).ids


@contextmanager
def _in_a_question(scenario, does: str):
    """Do this in the database before each search by meaning."""
    def first(conn, cursor, statement, *_):
        if "exact_vector_shortlist" in statement:
            conn.connection.cursor().execute(does)
    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", first)
    try:
        yield
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", first)


@pytest.mark.parametrize(("does", "cause"), [
    ("SELECT pg_sleep(60)", "questions_time"), ("SELECT 1/0", "question_unread")])
async def test_a_slow_or_failing_question_costs_the_wake_nothing_it_had(home, does, cause):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    without = await _wake(home)  # nothing has a vector yet
    assert without.cause == "question_without_vector" and "linked" in without.shown
    await _embed(home)
    assert (await _wake(home)).shown == without.shown | {"earlier", "earlier-message"}
    with _in_a_question(home, does):
        result = await _wake(home)
    assert (result.status, result.cause) == ("partial", cause)
    assert result.shown == without.shown
    assert result.agenda_stimuli == without.agenda_stimuli


async def test_what_was_found_and_cannot_be_loaded_costs_the_wake_nothing_it_had(home):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    without = await _wake(home)
    await _embed(home)

    def fail(conn, cursor, statement, parameters, *_):
        if "to_jsonb(graph_exchange)" in statement and "earlier" in str(parameters):
            conn.connection.cursor().execute("SELECT 1/0")
    sa.event.listen(home.engine.sync_engine, "before_cursor_execute", fail)
    try:
        result = await _wake(home)
    finally:
        sa.event.remove(home.engine.sync_engine, "before_cursor_execute", fail)
    assert (result.status, result.cause) == ("partial", "question_unread")
    assert result.shown == without.shown


@pytest.mark.parametrize("reads", [True, False])
async def test_a_post_asks_unless_its_person_has_turned_reading_off(home, reads):
    await home.social("post", PERSON)
    await home.claim("alike", content={"text": "Generated social item"})
    await _embed(home)
    if not reads:
        home.persons = replace(home.persons, _social_off=frozenset({PERSON}))
    post = GraphStimulus(UNIT, "new_item", "post", AT, "social_item", None, PERSON)
    assert (await _questions(home, post)).asking == (("post",) if reads else ())
    assert ("alike" in (await _wake(home, post)).shown) is reads


async def test_talks_ask_before_pictures_and_none_of_it_is_an_answer(home):
    async with home.engine.begin() as conn:
        native = await visual_message(conn, "sent-with", at=AT, stimulus=None)
        await write_media_items(conn, native, (blob("sent-with"),))
        picture = await conn.scalar(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.table_name == "media_item"))
    await home.exchange("now", OVEN, at=AT - timedelta(hours=1))
    seen = GraphStimulus(UNIT, "new_item", picture, AT, "media_item", ROOM, PERSON)
    asked = await _questions(home, seen, _message("now"))
    assert asked == WakeQuestions(
        ("now", picture), frozenset({"now", "now-message", picture, "sent-with"}))


async def test_the_newest_talks_ask_and_what_is_left_out_is_told(home):
    talks = [f"talk-{hour}" for hour in range(MAX_QUESTIONS + 1)]
    for hour, talk in enumerate(talks):
        await home.exchange(talk, OVEN, at=AT - timedelta(hours=hour))
    asked = await _questions(home, *(_message(talk) for talk in reversed(talks)))
    assert (asked.asking, asked.cause) == (tuple(talks[:-1]), "questions_bound")
    assert talks[-1] in asked.own


async def test_a_message_in_no_talk_yet_asks_nothing_and_that_is_told(home):
    await home.item("now-message", OVEN)
    asked = await _questions(home, _message("now"))
    assert (asked.asking, asked.cause) == ((), "question_unread")


async def _ask(scenario, bounds: RetrievalBounds, *asking: str, **anchors):
    """Read with one talk for each question, which has those words."""
    for number, text in enumerate(asking):
        await scenario.exchange(f"asks-{number}", text, at=AT - timedelta(hours=number))
    await _embed(scenario)
    came_in = tuple(GraphRow(UNIT, f"asks-{number}-message", "item", "messages", "live", AT)
                    for number in range(len(asking)))
    return await scenario.service(model=MODEL).retrieve(
        READ, RetrievalAnchors(came_in=came_in, **anchors), bounds)


async def test_talks_take_turns_and_their_own_words_take_no_place(home):
    for turn in range(4):
        await home.claim(f"oven-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"ferry-{turn}", content={"text": f"ferry pier {turn}"})
    found = await _ask(home, replace(BOUNDS, rows=8), "oven door", "ferry pier")
    kinds = [row.graph_id.partition("-")[0] for row in found.rows]
    assert sorted(kinds) == ["ferry", "ferry", "oven", "oven"]
    assert (found.status, found.limits) == ("partial", ("rows", "depth"))


async def test_what_is_found_leaves_the_walk_half_of_the_places(home):
    await home.entity("start")
    for turn in range(6):
        await home.claim(f"found-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"linked-{turn}", content={"text": f"harbour {turn}"})
        await write_edge(home, f"linked-{turn}", "start", "about")
    result = await _ask(home, replace(BOUNDS, rows=7), "oven door", graph_ids=("start",))
    kinds = [row.graph_id.partition("-")[0] for row in result.rows]
    assert (kinds.count("found"), kinds.count("linked"), len(kinds)) == (3, 3, 7)


async def test_where_no_place_is_free_nothing_is_asked(home):
    await home.entity("start")
    await home.claim("found", content={"text": "oven door"})
    with _in_a_question(home, "SELECT 1/0"):
        result = await _ask(home, replace(BOUNDS, rows=1), "oven door", graph_ids=("start",))
    assert [row.graph_id for row in result.rows] == ["start"]
    assert (result.status, result.limits, result.cause) == ("partial", ("rows",), None)
