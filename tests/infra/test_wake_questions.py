"""A wake asks memory with what woke it, by stored vectors and inside its own reading scope."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from collections import Counter
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import (
    ACQUAINTANCE,
    ROW,
    Lineage,
    LineageEntry,
    LiveRoom,
    message,
)
from nora.domain.media import MediaObject
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory import ActAuthority, WakeInput, act_pass, wire
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.wake_questions import (
    LEADING_NOTES,
    MAX_ENTITIES,
    MAX_QUESTIONS,
    WITH_NOTES,
    SqlWakeQuestions,
)
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.testing.query_embedder import DIMENSIONS, FakeQueryEmbedder, bag_of_words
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
from tests.infra.test_search_by_words import _everyday

MODEL = "generated-model"
SEARCH = "exact_vector_shortlist"
WHOLE_UNIT = PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT)
EARLIER = AT - timedelta(days=30)
OVEN = "the oven door hangs loose again"
#: The same thing without one of its words.
STOVE = "焗爐隻手柄甩咗"
HARBOUR = "harbour stall"


@pytest.fixture
async def home(scenario):
    """Ben in one room and May in another, whom nothing joins."""
    scenario.persons = replace(scenario.persons, by_person={
        PERSON: PersonRef(PERSON, "Ben"), OTHER: PersonRef(OTHER, "May")})
    await pointers(scenario)
    return scenario


async def _embed(scenario, *without: str, alike: str = "") -> None:
    """Give every row the vector of its text, as the worker would, and `alike` that of the oven."""
    s = GRAPH_SEARCH.c
    async with scenario.engine.begin() as conn:
        for key, text in (await conn.execute(sa.select(s.graph_id, s.text))).all():
            if key not in without:
                await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id == key).values(
                    embedding=bag_of_words(OVEN if key == alike else text),
                    embedding_model=MODEL))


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


async def _add(scenario, *came_in: str, rows: int, depth: int = 2,
               until: float | None = None, ceiling=None, room=READ):
    """A finished read from these rows, and the same with what is like what came in."""
    base = await scenario.service(model=MODEL).retrieve(
        room, RetrievalAnchors(("start",)), replace(
            BOUNDS, rows=rows, depth=depth, ceiling=ceiling))
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    questions = SqlWakeQuestions(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access), MODEL)
    return base, await questions.add_to(
        base, came_in, room, frozenset(), None, NOW,
        asyncio.get_running_loop().time() + 10 if until is None else until)


def _said_in(room: str) -> dict:
    """The source of a row that Nora wrote from what was said there."""
    return {"origin_room": room,
            "lineage": Lineage.of({ROW: (message(f"signal:{room}"),)}).to_json()}


async def _note(home, key: str, *cites: str, about=(), text: str = OVEN, **fields) -> None:
    await home.claim(key, content={"text": text}, **(_said_in(ROOM) | fields))
    for kind, targets in (("cites", cites), ("about", about)):
        for target in targets:
            await write_edge(home, key, target, kind)


def _entities(result) -> str:
    return str(next(block for block in result.blocks if block.name == "entities").body)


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
async def test_a_talk_without_its_own_vector_does_not_ask_by_meaning_and_that_is_told(home, why):
    await home.exchange("earlier", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    await _embed(home, *(["now"] if why == "not embedded yet" else ()), alike="earlier")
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
    await _embed(home, alike="earlier")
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
    await home.exchange("earlier", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    later = NOW - timedelta(minutes=5)
    async with home.engine.begin() as conn:
        if change == "went on":
            await conn.execute(sa.update(GRAPH_EXCHANGE).where(
                GRAPH_EXCHANGE.c.graph_id == "now").values(asserted_at=later))
        else:
            await _edit(conn, "now-message", later)
    await _embed(home, alike="earlier")
    assert "earlier" in (await _wake(home)).shown
    replayed = await _wake(home, ceiling=NOW - timedelta(minutes=10))
    assert replayed.status == "partial" and "earlier" not in replayed.shown
    assert "now-message" in replayed.shown


@pytest.mark.parametrize("later", ["reading", "nothing"])
async def test_a_picture_does_not_ask_at_a_clock_with_the_vector_of_a_later_reading(home, later):
    await home.exchange("earlier", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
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
    await _embed(home, alike="earlier")
    seen = GraphStimulus(UNIT, "new_item", picture, AT, "media_item", ROOM, PERSON)
    assert "earlier" in (await _wake(home, seen)).shown
    replayed = await _wake(home, seen, ceiling=clock)
    assert ("earlier" in replayed.shown) is (later == "nothing")
    assert replayed.cause == ("question_without_vector" if later == "reading" else None)


@contextmanager
def _in_a_question(scenario, does: str, meanwhile=lambda: None, *, before=SEARCH):
    """Do this in the database before each such statement of a question."""
    def first(conn, cursor, statement, parameters, *_):
        if before in f"{statement} {parameters}":
            meanwhile()
            conn.connection.cursor().execute(does)
    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", first)
    try:
        yield
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", first)


@pytest.mark.parametrize(("does", "before", "cause"), [
    ("SELECT pg_sleep(60)", SEARCH, "questions_time"),
    ("SELECT 1/0", SEARCH, "questions_unread"),
    ("SELECT 1/0", "SELECT graph_search.embedding", "questions_unread"),
])
async def test_a_slow_or_failing_question_costs_the_wake_nothing_it_had(
    home, does, before, cause,
):
    await home.exchange("earlier", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    without = await _wake(home)  # nothing has a vector yet
    assert without.cause == "question_without_vector" and "linked" in without.shown
    await _embed(home, alike="earlier")
    assert (await _wake(home)).shown == without.shown | {"earlier", "earlier-message"}
    with _in_a_question(home, does, before=before):
        soon = asyncio.get_running_loop().time() + 5  # and not the whole time of a wake
        result = await _wake(home, scope=replace(WHOLE_UNIT, read_deadline=soon))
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
    assert len(base.rows) == 4 and result == replace(base, entities=())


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
    assert _keys(base) == _keys(result) == ["start"]


async def test_nothing_is_asked_when_nothing_came_in(home):
    await home.entity("start")
    base, result = await _add(home, rows=9, until=0)  # a read without time would be told
    assert result == replace(base, entities=())


async def test_a_talk_whose_searches_agree_leaves_the_others_their_places(home):
    await home.entity("start")
    await _everyday(home, 9)
    for turn in range(3):
        await home.claim(f"shown-{turn}", content={"text": "oven door"})
        await write_edge(home, f"shown-{turn}", "start", "about")
    for turn in range(5):
        await home.claim(f"oven-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"ferry-{turn}", content={"text": f"ferry pier {turn}"})
    for number, text in enumerate(("oven door", "ferry pier")):
        await home.exchange(f"asks-{number}", text, at=AT - timedelta(hours=number))
    # The ferry is found by words alone, the oven by meaning too.
    await _embed(home, "asks-1", *(f"ferry-{turn}" for turn in range(5)))
    _, result = await _add(home, "asks-0-message", "asks-1-message", rows=9)
    found = [key.partition("-")[0] for key in _keys(result) if key.startswith(("oven", "ferry"))]
    assert sorted(found) == ["ferry", "ferry", "oven", "oven"]


async def test_of_too_many_talks_the_newest_ask_and_that_is_told(home):
    await home.entity("start")
    for hour in range(MAX_QUESTIONS + 1):
        await home.exchange(f"talk-{hour}", OVEN, at=AT - timedelta(hours=hour))
    await _embed(home, f"talk-{MAX_QUESTIONS}")
    keys = [f"talk-{hour}-message" for hour in reversed(range(MAX_QUESTIONS + 1))]
    _, result = await _add(home, *keys, rows=8)
    assert result.cause == "questions_unread"  # and not that the oldest has no vector
    _, result = await _add(home, *keys[1:], rows=8)
    assert result.cause is None


async def test_a_message_in_no_talk_asks_nothing_and_that_is_told(home):
    await home.entity("start")
    await home.item("now-message", OVEN)
    await home.claim("alike", content={"text": OVEN})
    await _embed(home)
    base, result = await _add(home, "now-message", rows=8)
    assert (_keys(result), result.cause) == (_keys(base), "questions_unread")


async def test_an_earlier_talk_is_found_by_its_words_but_not_by_who_was_in_it(home):
    await _everyday(home, 9)
    await home.exchange("earlier", "an oven, 焗爐", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("chatter", "good night", at=EARLIER, sender_name="Tracy")
    await home.exchange("now", OVEN, sender_name="Tracy")  # and no row has a vector
    result = await _wake(home)
    assert "earlier" in result.shown and "chatter" not in result.shown


@pytest.mark.parametrize("shown", [True, False])
async def test_a_note_leads_to_the_earlier_talk_it_cites_that_is_nothing_like_this_one(
    home, shown,
):
    await home.entity("start")
    for talk in ("earlier", "other"):
        await home.exchange(talk, "Friday at eight", at=EARLIER)
    await _note(home, "note", "earlier-message", about=("start",) if shown else ())
    await home.exchange("now", OVEN)
    await _embed(home, "earlier", "other")
    base, result = await _add(home, "now-message", rows=20, depth=1)
    assert ("note" in _keys(base)) is shown and "earlier" not in _keys(base)
    assert {"note", "earlier"} <= set(_keys(result)) and "other" not in _keys(result)


async def test_of_the_talks_a_note_cites_the_newest_comes_first(home):
    await home.entity("start")
    for number in (2, 0, 1):
        await home.exchange(f"talk-{number}", "Friday", at=AT - timedelta(days=number + 1))
    await _note(home, "note", *(f"talk-{number}-message" for number in range(3)))
    await home.exchange("now", OVEN)
    await _embed(home, *(f"talk-{number}" for number in range(3)))
    _, result = await _add(home, "now-message", rows=7)
    assert _keys(result)[1:] == ["note", "talk-0", "talk-1"]


@pytest.mark.parametrize("private", ["note", "talk"])
async def test_nothing_private_leads_a_groups_wake_anywhere_or_is_led_to(home, private):
    where = {"room": DM, "dm": True} if private == "talk" else {"room": OTHER_ROOM}
    await home.exchange("earlier", "Friday at eight", person=OTHER, at=EARLIER, **where)
    await _note(home, "note", "earlier-message", **_said_in(DM if private == "note" else ROOM))
    await home.entity("oven", **_said_in(DM))
    await write_edge(home, "note", "oven", "about")
    await home.exchange("now", OVEN)
    await _embed(home, "earlier")
    result = await _wake(home)
    assert not {"earlier", "earlier-message", "oven"} & result.shown
    assert ("note" in result.shown) is (private == "talk")


async def test_only_the_nearest_notes_lead_on(home):
    await home.entity("start")
    for turn in range(LEADING_NOTES + 1):
        await home.exchange(f"talk-{turn}", f"Friday {turn}", at=EARLIER)
        await _note(home, f"note-{turn}", f"talk-{turn}-message",
                    text="oven door" + " and more" * turn)
    await home.exchange("now", "oven door")
    await _embed(home, *(f"talk-{turn}" for turn in range(LEADING_NOTES + 1)))
    _, result = await _add(home, "now-message", rows=60)
    led_to = {key for key in _keys(result) if key.startswith("talk-")}
    assert led_to == {f"talk-{turn}" for turn in range(LEADING_NOTES)}


async def test_what_more_searches_agree_on_comes_first(home):
    await home.entity("start")
    await _everyday(home, 9)
    await _note(home, "both", text="oven door and ferry pier")
    for name, text in (("oven", "oven door"), ("ferry", "ferry pier")):
        await _note(home, name, text=text)
        await home.exchange(f"asks-{name}", text)  # and no row has a vector
    _, result = await _add(home, "asks-oven-message", "asks-ferry-message", rows=3)
    assert _keys(result)[1:] == ["both"]


async def test_a_replay_follows_no_note_and_shows_no_title_of_later(home):
    for when in ("before", "after"):
        await home.exchange(when, f"Friday {when}", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.entity("oven", name="the oven")
    await _note(home, "old", "before-message", about=("oven",))
    await home.exchange("now", OVEN)
    clock = NOW - timedelta(minutes=10)
    later = {"asserted_at": NOW - timedelta(minutes=5)}
    await _note(home, "new", "after-message", about=("oven",), text=f"{OVEN} today", **later)
    async with home.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "old").values(
            title="A named fault", parts_checked_at=later["asserted_at"]))
    await _embed(home, "before", "after")
    live, replayed = await _wake(home), await _wake(home, ceiling=clock)
    assert {"before", "after"} <= live.shown and "A named fault" in _entities(live)
    assert "before" in replayed.shown and not {"after", "new"} & replayed.shown
    assert _entities(replayed).endswith(f"Its newest notes: {OVEN}.")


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
                         "Its newest notes: oven &lt;fact 3&gt;; oven &lt;fact 2&gt;; "
                         "oven &lt;fact 1&gt;.")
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
    things = [(row.graph_id, notes) for row, notes in result.entities if row.graph_id != "start"]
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


@pytest.mark.parametrize(("before", "cause", "lost"), [
    ("word_ranks", "words", {"worded"}),
    ("'cites', 'about'", "notes", {"led-to"}),
    ("entity.pointer_kind IS NULL", "nearest_entities", set()),
    ("edge.dst_id = $", "entities", {"entity"}),
])
@pytest.mark.parametrize(("does", "how"), [("SELECT pg_sleep(60)", "time"),
                                           ("SELECT 1/0", "unread")])
async def test_a_slow_or_failing_part_loses_nothing_that_the_others_found(
    home, before, cause, lost, does, how,
):
    await _everyday(home, 9)
    await home.exchange("alike", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("worded", "an oven", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("led-to", "Friday", room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await _note(home, "note", "led-to-message")
    await home.entity("entity", name=OVEN)
    await home.exchange("now", OVEN)
    await _embed(home, "worded", "led-to", alike="alike")
    everything = {"alike", "worded", "note", "led-to", "entity"}
    assert everything <= (await _wake(home)).shown
    with _in_a_question(home, does, before=before):
        soon = asyncio.get_running_loop().time() + 5  # and not the whole time of a wake
        result = await _wake(home, scope=replace(WHOLE_UNIT, read_deadline=soon))
    assert result.cause == f"{cause}_{how}" and result.shown & everything == everything - lost


@pytest.mark.parametrize(("breaks", "cause"), [("lexical", "words"), ("edge_batch", "notes")])
async def test_a_part_that_breaks_leaves_what_the_meaning_found(home, monkeypatch, breaks, cause):
    await home.exchange("alike", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    await _embed(home, alike="alike")

    works = getattr(SqlGraphRead, breaks)

    async def broken(read, *asked, **how):
        if breaks == "edge_batch" and asked[1:] != (("cites", "about"),):
            return await works(read, *asked, **how)  # the walk of the first read
        raise RuntimeError("generated failure")
    monkeypatch.setattr(SqlGraphRead, breaks, broken)
    result = await _wake(home)
    assert result.cause == f"{cause}_unread" and "alike" in result.shown


async def test_a_part_that_gets_no_connection_leaves_what_the_meaning_found(home, monkeypatch):
    await home.exchange("alike", STOVE, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("now", OVEN)
    await _embed(home, alike="alike")
    opens, opened = SqlGraphQueryEngine.open_audience, []

    def full(engine, *asked):
        opened.append(asked)
        if len(opened) > 1:  # the first is of the questions themselves
            raise sa.exc.TimeoutError("generated: no connection is free")
        return opens(engine, *asked)
    add_to = SqlWakeQuestions.add_to

    async def adds(*asked, **how):
        monkeypatch.setattr(SqlGraphQueryEngine, "open_audience", full)
        return await add_to(*asked, **how)
    monkeypatch.setattr(SqlWakeQuestions, "add_to", adds)
    result = await _wake(home)
    assert len(opened) == 4 and result.cause == "words_unread" and "alike" in result.shown


async def test_what_is_written_while_a_wake_asks_costs_it_nothing_it_found(home, monkeypatch):
    await home.exchange("worded", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.entity("entity", name=OVEN)
    await home.exchange("now", OVEN)
    await _embed(home, "worded")
    opens, reads = SqlGraphQueryEngine.open_audience, []

    @asynccontextmanager
    async def meanwhile(engine, *asked):
        reads.append(asked)
        if len(reads) == 2:  # the words are asked for after this, on a read that sees it
            await _note(home, "new")
            await home.entity("new-entity", name=OVEN)
        async with opens(engine, *asked) as read:
            yield read
    lexical, brought = SqlGraphRead.lexical, set()

    async def searches(read, *asked, **how):
        found = await lexical(read, *asked, **how)
        brought.update(row.graph_id for row in found.values)
        return found
    add_to = SqlWakeQuestions.add_to

    async def adds(*asked, **how):
        monkeypatch.setattr(SqlGraphQueryEngine, "open_audience", meanwhile)
        monkeypatch.setattr(SqlGraphRead, "lexical", searches)
        return await add_to(*asked, **how)
    monkeypatch.setattr(SqlWakeQuestions, "add_to", adds)
    result = await _wake(home)
    assert {"new", "new-entity"} <= brought and not {"new", "new-entity"} & result.shown
    assert {"worded", "entity"} <= result.shown and result.cause is None
