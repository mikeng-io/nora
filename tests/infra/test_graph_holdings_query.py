"""A query over holdings on real Postgres, through the public door, in the threads world: what words
and ids find, where their links lead, and that nothing kept back shows, not by a way, a place or a
count (docs/design/api/contracts.md «Reading», docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry, unresolved
from nora.domain.managed import check_unavailable
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.schema import ROLLUP_BUILD
from nora.memory.adapters import query_engine_search
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import QuerySearch
from nora.testing.query_embedder import FakeQueryEmbedder, bag_of_words
from tests.infra.test_graph_holdings import NOW, TOKENS, Door, ago, claim, edge, intention
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, row
from tests.infra.test_graph_holdings_told import talk
from tests.infra.test_graph_threads import DM_A, DM_B, A, B, said_in
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

MODEL = "fixture-query-model"


async def ask(door: Door, viewer: str = A, **body: Any) -> tuple[int, Any]:
    response = await door.client.post(
        "/v1/graph/queries", headers={"Authorization": f"Bearer {TOKENS[viewer]}"},
        json={"collection": "holdings", "unit": UNIT, **body})
    return response.status, await response.json()


async def found(door: Door, viewer: str = A, **body: Any) -> Any:
    status, answer = await ask(door, viewer, **body)
    assert (status, answer["outcome"]) == (200, "ok"), answer
    return answer["payload"]


async def told(door: Door, viewer: str = A, **body: Any) -> str:
    """The whole answer but its read time and trace."""
    status, answer = await ask(door, viewer, **body)
    return json.dumps({"status": status, **{
        key: value for key, value in answer.items() if key not in ("when", "trace")}})


def ids(page: Any) -> list[str]:
    return [item["id"] for item in page["items"]]


def ways(page: Any) -> dict[str, list[tuple[str, str, str]]]:
    return {item["id"]: [(step["of"], step["type"], step["to"]) for step in item["way"]]
            for item in page["items"]}


async def thing(scenario: Any, key: str, name: str, **fields: Any) -> str:
    """A thing that rows are about, as admission writes one that was named in the group room."""
    await scenario.graph.create(ENTITY, {
        "id": key, "unit": UNIT, "kind": "entity", "basis": "inferred", "reasoning": "told",
        "confidence": "high", "state": "admitted", "exposure": "external", "writer": "fixture",
        "origin_room": said_in(ROOM), "asserted_at": ago(hours=2), "name": name, **fields})
    return key


async def stay(scenario: Any, key: str, person: str = A) -> str:
    """Where somebody was, as the mobility store computes it: told to them, and never a row."""
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status="current",
        ).returning(ROLLUP_BUILD.c.id))
    return await row(
        scenario, "presence_stays", key, room=None, people=(person,), exposure="location",
        lineage=Lineage.of({ROW: (LineageEntry("presence", person),)}).to_json(),
        subject_id=person, person_id=person, circle_id="circle", started_ts=0, ended_ts=1,
        build_id=build, build_lineage=[], lat=1.0, lng=1.0, radius_m=1.0, fix_count=1)


async def deed(scenario: Any, key: str, exposure: str = "internal") -> str:
    return await row(scenario, "graph_deed", key, pass_id=f"pass:{key}", text="What she did",
                     outcome="answered", exposure=exposure)


async def hike(scenario: Any) -> None:
    """A talk of two messages, what Nora made of it, and what she means to do about it."""
    await message(scenario, "item:when", "Shall we go up on Saturday?", at=ago(hours=5))
    await message(scenario, "item:yes", "Yes, at eight", person=B, at=ago(hours=4))
    await talk(scenario, "aggregate:talk", "item:when", "item:yes", minutes=240)
    await thing(scenario, "entity:rock", "Lion Rock")
    await claim(scenario, "claim:hike", content={"text": "They hike up Lion Rock on Saturday"},
                reasoning="deduced", confidence="medium", at=ago(hours=3))
    await edge(scenario, "claim:hike", "entity:rock", "about")
    await edge(scenario, "claim:hike", "aggregate:talk", "cites")
    await intention(scenario, "intention:remind", content="Remind them of water", at=ago(hours=2))
    await edge(scenario, "intention:remind", "claim:hike", "rests_on")


async def test_words_find_a_row_and_its_links_lead_on_what_was_worked_out_first(door, scenario):
    await hike(scenario)
    page = await found(door, words="hike")
    assert [(item["id"], item["kind"], item["basis"]) for item in page["items"]] == [
        ("claim:hike", "claim", "inferred"),
        ("intention:remind", "intention", "committed"),
        ("entity:rock", "entity", "inferred"),
        ("aggregate:talk", "aggregate", "computed"),
        ("item:yes", "item", "observed"), ("item:when", "item", "observed")]
    assert ways(page) == {
        "claim:hike": [],
        "intention:remind": [("intention:remind", "rests_on", "claim:hike")],
        "entity:rock": [("claim:hike", "about", "entity:rock")],
        "aggregate:talk": [("claim:hike", "cites", "aggregate:talk")],
        "item:yes": [("claim:hike", "cites", "aggregate:talk"),
                     ("aggregate:talk", "cites", "item:yes")],
        "item:when": [("claim:hike", "cites", "aggregate:talk"),
                      ("aggregate:talk", "cites", "item:when")]}
    assert {item["id"]: (item["words"], item["text"]) for item in page["items"]} == {
        "claim:hike": ("sent", "They hike up Lion Rock on Saturday"),
        "intention:remind": ("sent", "Remind them of water"),
        "entity:rock": ("sent", "Lion Rock"),
        "aggregate:talk": ("sent", "Shall we go up on Saturday?"),
        "item:yes": ("sent", "Yes, at eight"),
        "item:when": ("sent", "Shall we go up on Saturday?")}
    by_id = {item["id"]: item for item in page["items"]}
    assert (by_id["claim:hike"]["reasoning"], by_id["claim:hike"]["confidence"]) == (
        "deduced", "medium")
    assert by_id["claim:hike"]["lines"] == [{"type": "cites", "to": "aggregate:talk"}]
    assert (by_id["entity:rock"]["form"], by_id["entity:rock"]["reasoning"]) == ("thing", "told")
    assert (page["complete"], page["limits"], page["next_cursor"]) == (True, [], None)


async def test_a_row_of_one_answer_is_where_the_next_goes_on(door, scenario):
    """Search, lineage and neighbourhood are one read: each answer leads past the one before."""
    await hike(scenario)
    await claim(scenario, "claim:view", content={"text": "The view there is the best"})
    await edge(scenario, "claim:view", "entity:rock", "about")
    first = await found(door, words="water", limit=2)
    assert ids(first) == ["intention:remind", "claim:hike"]
    assert (first["complete"], first["limits"]) == (False, ["rows"])
    on = await found(door, ids=[ids(first)[-1]], limit=4)
    assert ids(on)[0] == "claim:hike" and "entity:rock" in ids(on)
    last = await found(door, ids=["entity:rock"])
    assert ways(last)["claim:view"] == [("claim:view", "about", "entity:rock")]
    assert ways(last)["claim:hike"] == [("claim:hike", "about", "entity:rock")]


async def test_words_and_ids_start_one_query_together(door, scenario):
    await hike(scenario)
    await claim(scenario, "claim:apart", content={"text": "Something else entirely"})
    page = await found(door, words="water", ids=["claim:apart"])
    assert {"claim:apart", "intention:remind", "claim:hike"} <= set(ids(page))
    assert ways(page)["claim:apart"] == ways(page)["intention:remind"] == []


async def test_an_old_id_leads_to_what_the_row_says_now(door, scenario):
    await claim(scenario, "claim:was", content={"text": "They meet at six"}, state="superseded")
    await claim(scenario, "claim:now", content={"text": "They meet at seven"},
                replaces="claim:was")
    page = await found(door, ids=["claim:was"])
    assert [(item["id"], item["text"]) for item in page["items"]] == [
        ("claim:now", "They meet at seven")]


async def test_a_row_told_as_another_leads_on_from_that_one(door, scenario):
    """A talk of one message is that message, and one that is only a picture that picture: each
    answers to its id, and leads to what was said of the talk."""
    await message(scenario, "item:alone", "Words said alone")
    await talk(scenario, "aggregate:alone", "item:alone")
    native = await message(scenario, "item:shown", "[image 000000]")
    await media(scenario, "item:picture", native)
    await talk(scenario, "aggregate:shown", "item:shown")
    for key, of in (("claim:words", "aggregate:alone"), ("claim:picture", "aggregate:shown")):
        await claim(scenario, key)
        await edge(scenario, key, of, "cites")
    for start, note in (("item:alone", "claim:words"), ("item:picture", "claim:picture")):
        page = await found(door, ids=[start])
        assert ways(page) == {note: [(note, "cites", start)], start: []}
        assert start in ways(await found(door, ids=[note]))


async def _bridge(scenario: Any, hidden: str) -> None:
    """What lies behind `hidden`, which alone joins it to `claim:shown`."""
    await edge(scenario, "claim:shown", hidden, "cites")
    await edge(scenario, "claim:behind", hidden, "cites")


async def _kept_back(scenario: Any, kind: str) -> str:
    """One row that A may not be given, or that no query ever gives."""
    key = f"kept:{kind}"
    if kind == "own stay":
        return await stay(scenario, key)
    if kind == "deed":
        return await deed(scenario, key)
    if kind == "deed marked external":
        return await deed(scenario, key, "external")
    if kind == "another's direct room":
        await message(scenario, key, "Said in private", room=DM_B, person=B)
    elif kind == "another room":
        await message(scenario, key, "Said elsewhere", room=OTHER_ROOM, person=B)
    elif kind == "internal":
        await message(scenario, key, "Kept inside", exposure="internal")
    elif kind == "drawn from a direct room":
        await thing(scenario, key, "A secret", lineage=Lineage.of(
            {ROW: (unresolved(said_in(DM_B)),)}).to_json())
    elif kind == "another's fact":
        await claim(scenario, key, part="fact", identities=[B])
    elif kind == "a person's pointer":
        await thing(scenario, key, A, basis="computed", reasoning=None, confidence=None,
                    pointer_kind="identity", pointer_ref=A, origin_room=None)
    return key


@pytest.mark.parametrize("kind", [
    "own stay", "deed", "deed marked external", "another's direct room", "another room",
    "internal", "drawn from a direct room", "another's fact", "a person's pointer"])
async def test_no_way_passes_what_this_read_does_not_give(door, scenario, kind):
    """Not one byte tells that the row is there, or what is joined by it alone."""
    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    await claim(scenario, "claim:behind", content={"text": "Something else"})
    asks: list[dict[str, Any]] = [
        {"ids": ["claim:shown"]}, {"words": "dinner"}, {"words": "dinner", "limit": 1}]
    before = [await told(door, **one) for one in asks]
    await _bridge(scenario, await _kept_back(scenario, kind))
    assert [await told(door, **one) for one in asks] == before
    assert ids(await found(door, ids=["claim:shown"])) == ["claim:shown"]
    # The same two are joined where what lies between them is theirs to see.
    await message(scenario, "item:seen", "Said in the group")
    await _bridge(scenario, "item:seen")
    assert ways(await found(door, ids=["claim:shown"]))["claim:behind"] == [
        ("claim:shown", "cites", "item:seen"), ("claim:behind", "cites", "item:seen")]


async def test_a_row_of_ones_own_direct_room_is_on_the_way_without_its_words(door, scenario):
    await claim(scenario, "claim:own", room=DM_A, content={"text": "Wants to go alone"})
    await message(scenario, "item:own", "I would rather go alone", room=DM_A)
    await edge(scenario, "claim:own", "item:own", "cites")
    page = await found(door, ids=["claim:own"])
    assert [(item["id"], item["words"], item["text"]) for item in page["items"]] == [
        ("claim:own", "sent", "Wants to go alone"), ("item:own", "direct_room", None)]
    assert "rather" not in await told(door, words="alone")
    assert (await ask(door, B, ids=["claim:own"]))[1]["outcome"] == "nothing_found"


async def _many(scenario: Any, count: int, at: datetime) -> None:
    """`count` facts about B that say what is asked, each about the one thing too."""
    keys = [f"claim:hidden-{index:04}" for index in range(count)]
    planes = {"unit": UNIT, "state": "live", "exposure": "external", "writer": "fixture",
              "origin_room": said_in(ROOM), "asserted_at": at}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": kind, "table_name": kind}
            for one in keys for key, kind in ((one, "claim"), (f"edge:{one}", "edge"))])
        await conn.execute(sa.insert(CLAIM), [
            {**planes, "id": key, "kind": "claim", "basis": "inferred", "reasoning": "told",
             "confidence": "high", "part": "fact", "identities": [B],
             "content": {"text": "hike hike hike"}} for key in keys])
        await conn.execute(sa.insert(EDGE), [
            {**planes, "id": f"edge:{key}", "kind": "edge", "basis": "computed", "type": "about",
             "src_id": key, "dst_id": "entity:rock"} for key in keys])


async def test_what_is_kept_back_takes_no_place_and_is_not_counted(
    door, scenario, monkeypatch,
):
    """1,100 facts about somebody else match the words better, and are newer links of the one thing
    than all there is to see: more than a query gives, and than the links it follows of a row."""
    await hike(scenario)
    # A unit as large as one search takes: one row more that counts, and only its newest part is.
    monkeypatch.setattr(query_engine_search, "LEXICAL_SCOPE_ROWS", 4)
    asks: list[dict[str, Any]] = [
        {"words": "hike"}, {"words": "hike", "limit": 2}, {"ids": ["entity:rock"]},
        {"ids": ["entity:rock"], "limit": 2}]
    before = [await told(door, **one) for one in asks]
    await _many(scenario, 1100, NOW)
    assert [await told(door, **one) for one in asks] == before
    for whole in (await found(door, ids=["entity:rock"]), await found(door, words="hike")):
        assert (whole["complete"], whole["limits"]) == (True, [])


async def test_an_id_out_of_reach_reads_as_one_that_never_was(door, scenario):
    await claim(scenario, "claim:shown")
    for key in ("claim:b-direct", "claim:elsewhere"):
        await claim(scenario, key, room=DM_B if key == "claim:b-direct" else OTHER_ROOM)
        never = f"{key}-never"
        assert await told(door, ids=[key]) == await told(door, ids=[never])
        assert (await ask(door, ids=[key]))[1]["outcome"] == "nothing_found"
        assert await told(door, ids=[key, "claim:shown"]) == await told(
            door, ids=[never, "claim:shown"])
    assert ids(await found(door, B, ids=["claim:elsewhere"])) == ["claim:elsewhere"]


@pytest.mark.parametrize("fails", ["access", "changes"])
async def test_where_nobody_can_tell_what_may_be_shown_there_is_no_answer(door, scenario, fails):
    """Never an empty page, and nothing of what would have been on it."""
    await hike(scenario)
    if fails == "access":
        door.graph.scopes[A] = check_unavailable("fixture")
    else:
        door.graph.change_on = door.graph.calls + 2
    status, body = await ask(door, words="hike", ids=["claim:hike"])
    assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
    assert "claim:hike" not in json.dumps(body)


def _searches(door: Door, **how: Any) -> None:
    door.graph.engine._search = QuerySearch(FakeQueryEmbedder(**how), MODEL)


async def test_the_meaning_finds_what_no_word_does(door, scenario):
    await claim(scenario, "claim:noodles", content={"text": "They love wonton"})
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == "claim:noodles").values(
            embedding=bag_of_words("supper"), embedding_model=MODEL))
    assert (await ask(door, words="supper"))[1]["outcome"] == "nothing_found"
    _searches(door)
    page = await found(door, words="supper")
    assert (ids(page), page["complete"]) == (["claim:noodles"], True)


async def test_an_embedder_that_is_away_is_said_and_never_reads_as_nothing(door, scenario):
    await hike(scenario)
    _searches(door, fail=RuntimeError("away"))
    status, body = await ask(door, words="hike")
    assert (status, body["from"]) == (200, {
        "source": "graph.holdings", "complete": False, "failed": ["graph.holdings.meaning"]})
    assert ids(body["payload"])[0] == "claim:hike" and body["payload"]["complete"] is False
    status, body = await ask(door, words="zzzz")
    assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)


async def test_a_slow_part_ends_in_postgres_and_leaves_the_read_its_connection(door, scenario):
    await claim(scenario, "claim:after")
    budget = GraphReadBudget(anchors=8, candidates=8, edges=8, rows=8, seconds=60)
    async with door.graph.engine.open_member(UNIT, A, GraphReadTime(NOW), budget) as read:
        session = read._session
        session._deadline -= 59  # a second is left, so a statement has half of one
        with pytest.raises(sa.exc.DBAPIError) as slow:
            async with session.apart():
                await session._conn.execute(sa.text("SELECT pg_sleep(5)"))
        assert slow.value.orig.sqlstate == "57014"
        session._deadline += 59
        opened = await read.open_rows(("claim:after",))
    assert [one.graph_id for one in opened.values] == ["claim:after"]


@pytest.mark.parametrize("body", [
    {}, {"words": " "}, {"ids": []}, {"ids": [""]}, {"ids": [" claim:hike"]},
    {"ids": [f"claim:{n}" for n in range(51)]}, {"words": "x" * 501}, {"words": "hike\x00"},
    {"words": "hike", "open": True}, {"words": "hike", "limit": 0}, {"unit": " ", "words": "hike"},
    {"ids": ["x" * 129]}, {"words": "hike", "cursor": "eyJhIjoxfQ"}])
async def test_a_query_that_starts_nowhere_or_asks_what_it_cannot_is_refused(door, body):
    assert (await ask(door, **body))[0] == 400, body
