"""A search by words: a rare word counts for more than common ones, text is cut the same way in
every script, and words and meaning share the places."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry, message, said
from nora.domain.media import MediaObject
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.cognitive_graph_schema import GRAPH_EXCHANGE, GRAPH_SEARCH, MEDIA_ITEM
from nora.infra.sql.graph_words import words_of
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.fixtures.graph_query_called_oracle import check_seed_walk_budget
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    PERSON,
    READ,
    ROOM,
    SPOKEN,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

MODEL = "generated-model"
HERE = f"signal:{ROOM}"
EARLIER = ("Ben: the kayak has a crack near the seat again\nTracy: 下次划艇之前要搵人補返隻船\n"
           "Ben: Tom's workshop does fibreglass, I will ask on Friday")
LATER = ("May: I was thinking about the long weekend and whether we should all go somewhere, "
         "since the weather looks fine and nobody has to work on Monday. Tracy said she would like "
         "to be on the water, but did the kayak ever get repaired? 我怕隻船未補返, and if not "
         "then we need another plan, maybe the beach or a walk, and somebody has to book lunch.")


async def _claim(scenario, key: str, text: str, **more) -> None:
    await scenario.claim(key, content={"text": text}, **({"lineage": SPOKEN} | more))


async def _everyday(scenario, count: int = 40) -> None:
    for turn in range(count):
        await scenario.exchange(f"talk:day-{turn}", f"Ben and May: game on Friday {turn}")


async def _tool(scenario, query: str) -> list[str]:
    found = await specs(scenario)["graph_search"](query=query)
    return [key for _, key in found.get("keys", ())]


async def _gathered(scenario, query: str) -> list[str]:
    """What the words of `query` bring to a pass before it begins."""
    found = await scenario.service().retrieve(READ, RetrievalAnchors(query=query), BOUNDS)
    assert found.status != "unavailable", found.cause
    return [row.graph_id for row in found.rows]


@pytest.mark.parametrize("searched", [_tool, _gathered])
async def test_a_rare_word_counts_for_more_than_three_common_ones(scenario, searched):
    await _everyday(scenario)
    await _claim(scenario, "claim:rare", "Tom sold the harmonica")
    assert (await searched(scenario, "ben game friday harmonica"))[0] == "claim:rare"


@pytest.mark.parametrize("typed", [False, True], ids=["as most are", "typed by a person"])
async def test_a_rare_word_counts_for_more_among_talks_as_the_record_keeps_them(scenario, typed):
    store = SqlRecordStore(scenario.engine, registration=SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons)))
    for day in range(1, 31):
        at = AT - timedelta(days=day)
        await store.append(message=NormalizedMessage(
            platform="signal", conversation_id=ROOM, conversation_type="group",
            sender_id="fixture-account", sender_name="Ben", message_id=f"day-{day}",
            timestamp=int(at.timestamp() * 1000), typed_words=typed, raw={},
            body=f"Ben and May: game on Friday {day}",
        ), is_nora=False, person_id=PERSON, delivery_status=DeliveryStatus.SENT)
    async with scenario.engine.connect() as conn:
        x = GRAPH_EXCHANGE.c
        kept = (await conn.execute(sa.select(x.lineage).where(x.state == "live"))).scalars().all()
    assert kept == [[said(HERE).to_json()] if typed else {}] * 30
    await _claim(scenario, "claim:common", "Ben game Friday")
    await _claim(scenario, "claim:rare", "Tom sold the harmonica")
    assert (await _tool(scenario, "ben game friday harmonica"))[0] == "claim:rare"


@pytest.mark.parametrize("searched", [_tool, _gathered])
@pytest.mark.parametrize("query", [
    "獅子山", "上次去獅子山影嘅相喺邊", "邊個話 Tracy 去獅子山", "貓"])
async def test_a_phrase_inside_text_without_spaces_is_found(scenario, searched, query):
    for turn in range(20):
        await _claim(scenario, f"claim:day-{turn}", f"今晚大家一齊食飯傾偈{turn}")
    await _claim(scenario, "claim:hill", "阿May話星期六同隻貓行獅子山但係驚落雨")
    assert await searched(scenario, query) == ["claim:hill"]


@pytest.mark.parametrize("searched", [_tool, _gathered])
async def test_a_long_talk_finds_the_earlier_talk_about_the_same(scenario, searched):
    await _everyday(scenario)
    await scenario.exchange("talk:kayak", EARLIER, at=AT - timedelta(days=9))
    assert (await searched(scenario, LATER))[0] == "talk:kayak"


async def test_at_a_clock_a_picture_is_found_by_its_own_words_and_not_by_those_of_others(scenario):
    await _everyday(scenario, 9)
    store, pictures = SqlMediaObjectStore(scenario.engine), {}
    for title in ("a cracked kayak", "a late lunch"):
        key, sha = title.split()[-1], blob(title).sha256
        async with scenario.engine.begin() as conn:
            native = await visual_message(conn, title, at=AT, stimulus=None)
            await write_media_items(conn, native, (blob(title),))
            pictures[key] = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id).where(
                MEDIA_ITEM.c.sha256 == sha))
        await store.save(obj=MediaObject(sha, "image/jpeg", 1, "inbound", "", created_at_ms=1))
        assert await store.comprehend(
            sha256=sha, title=title, description="", content="", model="fixture")
    at_the_clock = replace(BOUNDS, ceiling=await scenario.now())
    found = await scenario.service().retrieve(
        READ, RetrievalAnchors(query="kayak"), at_the_clock)
    keys = {row.graph_id for row in found.rows}
    assert pictures["kayak"] in keys and pictures["lunch"] not in keys


async def test_the_longer_of_two_rows_with_a_word_comes_after(scenario):
    await _everyday(scenario, 3)
    await _claim(scenario, "claim:a-long", "Mia bought a tent. " + "It rained and we waited. " * 20)
    await _claim(scenario, "claim:b-short", "Mia bought a tent.")
    assert await _tool(scenario, "tent") == ["claim:b-short", "claim:a-long"]


async def test_a_question_whose_other_words_nobody_said_still_finds_by_common_ones(scenario):
    await _everyday(scenario, 20)
    for turn in range(20):
        await scenario.exchange(f"talk:cake-{turn}", f"Mia brought cake {turn}")
    await _claim(scenario, "claim:cake", "Mia brought cake")
    assert "claim:cake" in await _tool(scenario, "mia brought cake xylophone")


@pytest.mark.parametrize("searched", [_tool, _gathered])
@pytest.mark.parametrize(("query", "said"), [
    ("約行山", "星期日行山"), ("今晚食飯", "今晚加班"),
    ("violin harmonica", "Tom sold the violin")])
async def test_a_word_that_nobody_said_hides_no_row_with_one_that_was(
        scenario, searched, query, said):
    """Cutting a text without spaces makes words of its own, 約行 and 晚食, which nobody said."""
    await _everyday(scenario, 30)
    for turn in range(10):
        await scenario.exchange(f"talk:said-{turn}", f"{said} {turn}")
    await _claim(scenario, "claim:said", said)
    assert set(await searched(scenario, query)) >= {
        "claim:said", *(f"talk:said-{turn}" for turn in range(10))}


async def test_everyday_words_alone_are_not_enough_beside_a_rarer_one_that_was_said(scenario):
    await _everyday(scenario, 30)
    for turn in range(10):
        await scenario.exchange(f"talk:cake-{turn}", f"Mia brought cake {turn}")
    await scenario.exchange("talk:rare", "a harmonica")
    await _claim(scenario, "claim:everyday", "Ben game Friday")
    await _claim(scenario, "claim:often", "a cake")
    assert await _tool(scenario, "friday cake harmonica") == ["talk:rare"]


async def test_a_rare_word_after_hundreds_of_common_ones_is_still_asked_for(scenario):
    said = " ".join(f"word{number}" for number in range(300))
    for turn in range(2):
        await scenario.exchange(f"talk:{turn}", said)
    await scenario.exchange("talk:rare", "a harmonica")
    await _claim(scenario, "claim:rare", "Tom sold the harmonica")
    assert "claim:rare" in await _tool(scenario, f"{said} harmonica")


async def test_talks_without_any_text_measure_nothing_and_break_nothing(scenario):
    await scenario.exchange("talk:silent", "nothing yet")
    # Two sources, both open: told, and no row that anything is counted in.
    lineage = Lineage.of({ROW: (message(HERE), LineageEntry("message", PERSON, HERE))}).to_json()
    await _claim(scenario, "claim:tent", "Mia bought a tent", lineage=lineage)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == "talk:silent").values(text=""))
    assert await _tool(scenario, "tent") == ["claim:tent"]


@pytest.mark.parametrize("text,words", [
    ("學校 v8.0.3 at 10:30, don't", ["學校", "v8", "0.3", "at", "10:30", "don", "t"]),
    ("旅行去", ["旅行", "行去"]),
    # Korean parts its words but hangs endings on them, so it is cut like Chinese.
    ("학교에서", ["학교", "교에", "에서"]),
    # A compatibility form is a character like any other.
    ("\uf900\uf901", ["\uf900\uf901"]),
    ("カメラ party", ["カメ", "メラ", "party"]),
    ("Ünal Straße ЁЖ", ["ünal", "straße", "ёж"]),
    ("生日🎂🎉", ["生日", "🎂", "🎉"]),
    ("\ue000\ue001 \ua000", []),
])
async def test_a_text_is_cut_into_its_words_once(scenario, text, words):
    async with scenario.engine.connect() as conn:
        cut = await conn.scalar(sa.select(words_of(text, singles=False)))
    assert sorted(cut) == sorted(words)


async def test_a_row_holds_each_character_of_a_pair_once_more(scenario):
    async with scenario.engine.connect() as conn:
        cut = await conn.scalar(sa.select(words_of("貓 去街", singles=True)))
    assert sorted(cut) == sorted(["貓", "去街", "去", "街"])


async def test_words_are_the_same_whatever_language_the_database_sorts_by(scenario):
    async with scenario.engine.connect() as conn:
        cut = await conn.scalar(sa.text(
            """SELECT nora_graph_words('ISTANBUL' COLLATE "tr-TR-x-icu", false)"""))
    assert cut == ["istanbul"]


async def test_a_picture_of_a_thing_is_a_word(scenario):
    await _claim(scenario, "claim:cake", "生日快樂🎂🎉")
    await _claim(scenario, "claim:other", "生日快樂🎈")
    assert await _tool(scenario, "🎂") == ["claim:cake"]


async def test_a_question_in_another_language_keeps_its_place_beside_many_words(scenario):
    for turn in range(BOUNDS.rows + 5):
        await _claim(scenario, f"claim:words-{turn}", f"Who fixed the bicycle {turn}")
    await _claim(scenario, "claim:meant", "阿Tom上星期整返好架單車")
    async with scenario.engine.begin() as conn:
        # The question's vector, as the shared fake gives it to every text.
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == "claim:meant",
        ).values(embedding=[1.0] + [0.0] * 2047, embedding_model=MODEL))
    found = await scenario.service(model=MODEL).retrieve(
        READ, RetrievalAnchors(query="who fixed the bicycle"), BOUNDS)
    keys = [row.graph_id for row in found.rows]
    assert len(keys) == BOUNDS.rows and "claim:meant" in keys


@pytest.mark.parametrize("context", (False, True))
@pytest.mark.parametrize("talks", (4, 40))
async def test_the_order_is_the_one_worked_out_apart_from_the_search(scenario, talks, context):
    said = ("the kayak repair is done", "the kayak keys are lost again near the gate",
            "a repair came late", "tea with May")
    for turn in range(talks):
        await scenario.exchange(f"talk:{turn}", f"{said[turn % 4]} {turn}",
                                at=AT - timedelta(hours=1 + turn))
    await scenario.entity("ben", pointer_kind="identity", pointer_ref=PERSON)
    # A note about him, which the search finds as well, and one that only a link leads to.
    for key, about in (("about-him", "ben"), ("linked", "talk:3-message")):
        await scenario.claim(key, content={
            "text": "the kayak repair" if key == "about-him" else "Unlike"})
        await write_edge(scenario, key, about, "about" if key == "about-him" else "cites")
    s = GRAPH_SEARCH.c
    async with scenario.engine.begin() as conn:
        for turn in range(talks):
            near = [1.0, (turn * 7 % talks) * 0.01, *([0.0] * 2046)]
            await conn.execute(sa.update(GRAPH_SEARCH).where(s.graph_id == f"talk:{turn}").values(
                embedding=near, embedding_model=MODEL))
    asked = RetrievalAnchors(graph_ids=("talk:3",), query="when is the kayak repair")

    async def gather():
        await scenario.service(model=MODEL).retrieve(
            READ, asked, BOUNDS, now=AT, follows_links=context,
            claim_subjects=("ben",) if context else ())

    _, full = await check_seed_walk_budget(
        scenario.engine, gather, UNIT, MODEL, linked="linked" if context else None)
    assert full == (talks == 40)
