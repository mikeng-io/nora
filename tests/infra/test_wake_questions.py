"""A wake asks memory with the words of what woke it, inside its own reading scope."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.schema import MESSAGES
from nora.memory import ActAuthority, WakeInput, act_pass, wire
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors, RetrievalBounds
from nora.testing.memory_index import FakeQueryEmbedder, bag_of_words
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


async def _embed(scenario) -> None:
    """Give every row the vector of its text, as the worker would."""
    s = GRAPH_SEARCH.c
    async with scenario.engine.begin() as conn:
        for key, text in (await conn.execute(sa.select(s.graph_id, s.text))).all():
            await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id == key).values(
                embedding=bag_of_words(text), embedding_model=MODEL))


async def _wake(scenario, *woken, embedder=None, scope=WHOLE_UNIT, ceiling=None):
    """What a wake on these messages is shown, and what it asked."""
    await _embed(scenario)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    embedder = embedder or FakeQueryEmbedder()
    assembler = wire.pass_assembler(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        embedder, MODEL)
    stimuli = tuple(GraphStimulus(UNIT, "new_item", key, AT, "messages", room, person)
                    for key, room, person in woken)
    replayed = nullcontext() if ceiling is None else act_pass(ActAuthority(
        UNIT, pass_context=replace(PASS, unit=UNIT, room=None, ceiling=ceiling)))
    with replayed:
        result = await assembler.assemble("wake", WakeInput(stimuli), (), scope, NOW)
    related = next(b for b in result.blocks if b.name == "connected_records")
    return result, str(related.body), embedder.calls


async def test_an_earlier_talk_about_the_same_thing_is_shown_without_a_link_to_it(home):
    await home.exchange("earlier", "May says the oven door was loose", room=OTHER_ROOM,
                        person=OTHER, sender_name="May", at=EARLIER)
    await home.exchange("now", f"Ben {OVEN}", sender_name="Ben")
    result, related, asked = await _wake(home, ("now-message", ROOM, PERSON))
    assert asked == [OVEN]
    assert "earlier" in result.shown and "the oven door was loose" in related


async def test_a_talk_of_names_alone_brings_nothing(home):
    await home.exchange("earlier", "May and Ben at the harbour", room=OTHER_ROOM, person=OTHER,
                        sender_name="May", at=EARLIER)
    await home.exchange("now", "Ben! @May", sender_name="Ben")
    result, _, asked = await _wake(home, ("now-message", ROOM, PERSON))
    assert asked == [] and "earlier" not in result.shown
    assert "now-message" in result.shown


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
    result, _, _ = await _wake(home, ("now-message", ROOM, PERSON))
    assert "open" in result.shown
    assert not {"closed", "closed-message"} & result.shown


async def test_private_words_are_a_question_only_in_their_own_room(home):
    await home.exchange("secret", "a surprise party for the captain", room=DM, dm=True,
                        person=OTHER)
    await home.exchange("now", OVEN)
    woken = ("secret-message", DM, OTHER)
    _, _, asked = await _wake(home, ("now-message", ROOM, PERSON), woken)
    assert asked == [OVEN]
    private = PassScope(ReadingRoom("signal", DM), UNIT)
    _, _, asked = await _wake(home, woken, scope=private)
    assert asked == ["a surprise party for the captain"]


async def test_without_the_embedder_the_wake_goes_on_and_says_what_it_lacks(home):
    await home.exchange("earlier", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.claim("linked")
    await write_edge(home, "linked", "person-here", "about")
    await home.exchange("now", OVEN)
    down = FakeQueryEmbedder(fail=ConnectionError("down"))
    result, _, _ = await _wake(home, ("now-message", ROOM, PERSON), embedder=down)
    assert (result.status, result.cause) == ("partial", "query_embedding_failed")
    assert [s.graph_id for s in result.agenda_stimuli] == ["now-message"]
    assert {"now-message", "linked"} <= result.shown and "earlier" not in result.shown


async def test_a_replay_finds_only_what_was_there_at_its_clock(home):
    await home.exchange("before", OVEN, room=OTHER_ROOM, person=OTHER, at=EARLIER)
    await home.exchange("after", OVEN, room=OTHER_ROOM, person=OTHER,
                        at=NOW - timedelta(minutes=5))
    await home.exchange("now", OVEN)
    woken = ("now-message", ROOM, PERSON)
    live, _, _ = await _wake(home, woken)
    assert {"before", "after"} <= live.shown
    replayed, _, _ = await _wake(home, woken, ceiling=NOW - timedelta(minutes=10))
    assert "before" in replayed.shown and "after" not in replayed.shown


async def test_what_came_in_and_the_talks_it_stands_in_answer_no_question(home):
    await home.exchange("now", OVEN)
    async with home.engine.begin() as conn:
        native = await visual_message(conn, "sent-with", at=AT, stimulus=None)
        await write_media_items(conn, native, (blob("sent-with"),))
        picture = await conn.scalar(sa.select(REGISTRY.c.id).where(
            REGISTRY.c.table_name == "media_item"))
    stimuli = tuple(GraphStimulus(UNIT, "new_item", key, AT, source, ROOM, PERSON)
                    for key, source in (("now-message", "messages"), (picture, "media_item")))
    seeds = await reader(home).build(declaration("wake"), WakeInput(stimuli), WHOLE_UNIT, NOW)
    assert seeds.anchors.questions == (OVEN,)
    assert seeds.anchors.asked_by == {"now", "now-message", picture, "sent-with"}


async def _ask(scenario, bounds: RetrievalBounds, *questions: str, **anchors):
    await _embed(scenario)
    return await scenario.service(model=MODEL).retrieve(
        READ, RetrievalAnchors(questions=questions, **anchors), bounds)


async def test_two_talks_each_bring_their_own_and_their_own_words_take_no_place(home):
    for turn in range(4):
        await home.claim(f"oven-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"ferry-{turn}", content={"text": f"ferry pier {turn}"})
    await home.claim("own", content={"text": "oven door"})
    found = await _ask(home, replace(BOUNDS, rows=8), "oven door", "ferry pier",
                       asked_by=frozenset({"own"}))
    kinds = [row.graph_id.partition("-")[0] for row in found.rows]
    assert sorted(kinds) == ["ferry", "ferry", "oven", "oven"]
    assert (found.status, found.limits) == ("partial", ("rows",))


async def test_what_is_found_leaves_the_walk_half_of_the_places(home):
    await home.entity("start")
    for turn in range(6):
        await home.claim(f"found-{turn}", content={"text": f"oven door {turn}"})
        await home.claim(f"linked-{turn}", content={"text": f"harbour {turn}"})
        await write_edge(home, f"linked-{turn}", "start", "about")
    result = await _ask(home, replace(BOUNDS, rows=7), "oven door", graph_ids=("start",))
    kinds = [row.graph_id.partition("-")[0] for row in result.rows]
    assert (kinds.count("found"), kinds.count("linked"), len(kinds)) == (3, 3, 7)
