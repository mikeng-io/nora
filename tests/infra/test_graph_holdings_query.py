"""A query over holdings on real Postgres, through the public door, in the threads world: what words
and ids find, where their links lead, and that nothing kept back shows, not by a way, a place or a
count (docs/design/api/contracts.md «Reading», docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry, unresolved
from nora.domain.managed import check_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import _exchange_text
from nora.infra.sql.schema import ROLLUP_BUILD
from nora.memory.adapters import query_engine_search, query_engine_walk
from nora.memory.app.holding_query import find
from nora.memory.app.read_turns import ReadTurns
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import QuerySearch
from nora.obs.metrics import Metrics
from nora.testing.query_embedder import FakeQueryEmbedder, bag_of_words
from tests.infra.test_graph_holdings import (
    NOW,
    TOKENS,
    Door,
    ago,
    claim,
    edge,
    intention,
    route_of,
)
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, row
from tests.infra.test_graph_holdings_told import talk
from tests.infra.test_graph_threads import CANARY, DM_A, DM_B, A, B, _Graph, said_in
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT
from tests.web.outside_door import WHERE, outside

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


_FROM_B = Lineage.of({ROW: (unresolved(said_in(DM_B)),)}).to_json()
_ZEBRA = {"text": "Dinner with a zebra"}


async def _bridge(scenario: Any, hidden: str, **fields: Any) -> None:
    """What lies behind `hidden`, which alone joins it to `claim:shown`, by two links."""
    for start in ("claim:shown", "claim:behind"):
        await edge(scenario, start, hidden, "cites", **fields)
    await edge(scenario, "claim:shown", hidden, "draws_on", **fields)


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
        await claim(scenario, key, exposure="internal", content=_ZEBRA)
    elif kind == "drawn from a direct room":
        await thing(scenario, key, "A secret zebra", lineage=_FROM_B)
    elif kind == "another's fact":
        await claim(scenario, key, part="fact", identities=[B], content=_ZEBRA)
    elif kind == "a person's pointer":
        await thing(scenario, key, A, basis="computed", reasoning=None, confidence=None,
                    pointer_kind="identity", pointer_ref=A, origin_room=None)
    elif kind == "own direct room":
        await claim(scenario, key, room=DM_A, content=_ZEBRA)
    elif kind == "told of a place":
        await claim(scenario, key, exposure="location", content=_ZEBRA)
    elif kind == "an intention that ended":
        await intention(scenario, key, state="ended", content="See a zebra")
    return key


_NEVER = ("own stay", "deed", "deed marked external", "another's direct room", "another room",
          "internal", "drawn from a direct room", "another's fact", "a person's pointer")
#: What is theirs to see, and may not leave by an MCP client.
_NEVER_LEAVES = ("own direct room", "told of a place", "an intention that ended")
#: What the tables tell without the row being admitted, so that it takes none of a bound either.
_TOLD_BY_TABLE = {"own stay", "deed", "deed marked external", "another's fact",
                  "a person's pointer", "drawn from a direct room", "an intention that ended"}


@pytest.fixture
async def leaves(scenario: Any, aiohttp_client: Any) -> Door:
    """The same route, asked by an MCP client of A."""
    graph = _Graph(scenario)
    client = await outside(aiohttp_client, A, routes=(route_of(graph),))
    return Door(client._client, graph, Metrics())


@pytest.mark.parametrize(("by", "kind"), [
    *(("person", kind) for kind in _NEVER), *(("client", kind) for kind in _NEVER_LEAVES)])
async def test_no_way_passes_what_this_read_does_not_give(
    door, leaves, scenario, monkeypatch, by, kind,
):
    """Not one byte tells that the row is there, or what is joined by it alone: not by what it
    says, by its id, by its links or by a bound it filled."""
    asked = door if by == "person" else leaves
    for shown in ("claim:shown", "claim:behind"):
        await claim(scenario, shown, content={"text": f"Dinner was good: {shown[6:]}"})
    # An older link, which those to what is kept back would push out if they were examined.
    await claim(scenario, "claim:near", content={"text": "A walk by the sea"})
    await edge(scenario, "claim:shown", "claim:near", "cites", at=ago(hours=9))
    if kind in _TOLD_BY_TABLE:
        # As if a unit were as large as one search takes, and a row had all the links it follows.
        monkeypatch.setattr(query_engine_search, "LEXICAL_SCOPE_ROWS", 3)
        monkeypatch.setattr(query_engine_walk, "LINKS_EXAMINED", (1, 1))
    asks: list[dict[str, Any]] = [
        {"ids": ["claim:shown"]}, {"words": "dinner"}, {"words": "dinner", "limit": 1},
        {"words": "zebra"}, {"words": "dinner zebra", "limit": 1}]
    before = [await told(asked, **one) for one in asks]
    kept = await _kept_back(scenario, kind)
    never = await told(asked, ids=["kept:never"])
    # A link holds the sources of its ends, as its writer gives it them.
    await _bridge(scenario, kept, **({"lineage": _FROM_B} if "drawn" in kind else {}))
    assert [await told(asked, **one) for one in asks] == before
    assert await told(asked, ids=[kept]) == never
    assert ids(await found(asked, ids=["claim:shown", kept])) == ["claim:shown", "claim:near"]
    if by == "client":
        # It is there for the person, and only what leaves is narrower.
        assert kept in ids(await found(door, ids=[kept]))
    # The same two are joined where what lies between them is theirs to see.
    await message(scenario, "item:seen", "Said in the group")
    await _bridge(scenario, "item:seen")
    monkeypatch.undo()
    assert ways(await found(asked, ids=["claim:shown"]))["claim:behind"] == [
        ("claim:shown", "draws_on", "item:seen"), ("claim:behind", "cites", "item:seen")]
    # Nor does a way pass a row that could be walked over and was not opened after all.
    monkeypatch.setattr(asked.graph.engine, "open_member", _without(
        asked.graph.engine.open_member, "item:seen"))
    assert ids(await found(asked, ids=["claim:shown"])) == ["claim:shown", "claim:near"]


def _without(opens: Any, lost: str) -> Any:
    """Member reads that do not open the row `lost`, though links lead to it."""
    @asynccontextmanager
    async def open_member(*args: Any, **how: Any) -> AsyncIterator[Any]:
        async with opens(*args, **how) as read:
            whole = read.open_rows

            async def open_rows(keys: tuple[str, ...], **as_: Any) -> Any:
                return await whole(tuple(key for key in keys if key != lost), **as_)
            read.open_rows = open_rows
            yield read
    return open_member


async def test_a_row_of_ones_own_direct_room_is_on_the_way_without_its_words(door, scenario):
    await claim(scenario, "claim:own", room=DM_A, content={"text": "Wants to go alone"})
    await message(scenario, "item:own", "I would rather go alone", room=DM_A)
    await edge(scenario, "claim:own", "item:own", "cites")
    page = await found(door, ids=["claim:own"])
    assert [(item["id"], item["words"], item["text"]) for item in page["items"]] == [
        ("claim:own", "sent", "Wants to go alone"), ("item:own", "direct_room", None)]
    assert "rather" not in await told(door, words="alone")
    assert (await ask(door, B, ids=["claim:own"]))[1]["outcome"] == "nothing_found"


async def _many(scenario: Any, count: int, at: datetime, **fields: Any) -> None:
    """`count` claims that say what is asked, about the one thing too; facts about B by default."""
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
             "content": {"text": "hike hike hike"}, **fields} for key in keys])
        await conn.execute(sa.insert(EDGE), [
            {**planes, "id": f"edge:{key}", "kind": "edge", "basis": "computed", "type": "about",
             "src_id": key, "dst_id": "entity:rock"} for key in keys])


@pytest.mark.parametrize("fields", [
    {}, *({"state": state, "part": "situation", "identities": [A]}
          for state in ("superseded", "hidden"))], ids=["another's", "gave way", "hidden"])
async def test_what_is_kept_back_takes_no_place_and_is_not_counted(
    door, scenario, monkeypatch, fields,
):
    """1,100 facts about somebody else, or versions that are gone, match the words better, and are
    newer links of the one thing than all there is to see: more than a query gives, and than the
    links it follows of a row."""
    await hike(scenario)
    # A unit as large as one search takes: one row more that counts, and only its newest part is.
    monkeypatch.setattr(query_engine_search, "LEXICAL_SCOPE_ROWS", 4)
    asks: list[dict[str, Any]] = [
        {"words": "hike"}, {"words": "hike", "limit": 2}, {"ids": ["entity:rock"]},
        {"ids": ["entity:rock"], "limit": 2}]
    before = [await told(door, **one) for one in asks]
    await _many(scenario, 1100, NOW, **fields)
    assert [await told(door, **one) for one in asks] == before
    for whole in (await found(door, ids=["entity:rock"]), await found(door, words="hike")):
        assert (whole["complete"], whole["limits"]) == (True, [])


async def test_what_one_start_has_in_plenty_never_keeps_back_what_another_leads_to(
    door, scenario,
):
    """70 newer links of the first lead to what A may not see, and the second has more neighbours
    than there are places: the one row the first leads to has its place all the same."""
    for start in ("claim:a", "claim:b"):
        await claim(scenario, start)
    await message(scenario, "item:target", "Said in the group")
    await edge(scenario, "claim:a", "item:target", "cites", at=ago(hours=9))
    for number in range(70):
        key = await message(scenario, f"item:away-{number}", room=OTHER_ROOM, person=B) and (
            f"item:away-{number}")
        await edge(scenario, "claim:a", key, "cites")
    for number in range(8):
        await message(scenario, f"item:near-{number}", "Said in the group too")
        await edge(scenario, "claim:b", f"item:near-{number}", "cites")
    page = await found(door, ids=["claim:a", "claim:b"], limit=4)
    assert len(ids(page)) == 4 and ways(page)["item:target"] == [
        ("claim:a", "cites", "item:target")]
    assert page["limits"] == ["rows"]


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


NORTH, EAST = WHERE.split(", ")


async def _hidden_words(scenario: Any) -> None:
    """Rows with a coordinate in them, one that is withheld whole, and a talk with both."""
    await claim(scenario, "claim:spot", content={"text": f"They camped at {WHERE} on the ridge"})
    await claim(scenario, "claim:called", content={"text": "A good night"},
                title=f"Camp {WHERE} ridge")
    await intention(scenario, "intention:spot", content=f"Go back to {WHERE} by the ridge")
    await thing(scenario, "entity:spot", f"The ridge ({WHERE})")
    await claim(scenario, "claim:withheld", content={"text": f"The ridge and {CANARY} tapir"})
    said = {"item:plain": "The ridge was cold", "item:spot": f"Tent is at {WHERE}",
            "item:withheld": f"{CANARY} okapi", "item:long": f"{'so ' * 1000}{WHERE}"}
    for number, (key, body) in enumerate(said.items()):
        await message(scenario, key, body, at=ago(minutes=60 - number))
    await talk(scenario, "aggregate:mixed", *said, minutes=50)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id == "aggregate:mixed").values(text=_exchange_text(
                [{"sender_name": "A", "line": body} for body in said.values()])))  # type: ignore[misc]
    # Talks enough that how many hold a word tells how rare it is.
    for number in range(8):
        await talk(scenario, f"aggregate:ridge-{number}", "item:plain", "item:spot")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_EXCHANGE).where(
            GRAPH_EXCHANGE.c.graph_id.like("aggregate:ridge-%")).values(text="A: Up the ridge"))


@pytest.mark.parametrize("by", ["person", "client"])
async def test_words_are_looked_for_only_in_what_is_shown(door, leaves, scenario, by):
    """A digit of a masked coordinate, or a word of a text that is withheld, finds no row, and
    beside another word it moves, adds and weighs nothing. What is shown of the same rows finds
    them."""
    asked = door if by == "person" else leaves
    _searches(asked, titles=True)
    await _hidden_words(scenario)
    await claim(scenario, "claim:clear", content={"text": "A ridge, a ridge and a lake"})
    async with scenario.engine.begin() as conn:
        # The index holds them all: only that they are not shown keeps them from being found.
        held = (await conn.scalars(sa.select(GRAPH_SEARCH.c.text))).all()
    assert all(any(word in text for text in held) for word in (
        WHERE, CANARY, "tapir", "okapi", EAST))
    nothing = await told(asked, words="unheardof")
    for words in (WHERE, NORTH, EAST, CANARY, "tapir", "okapi", f"{NORTH} tapir okapi"):
        assert await told(asked, words=words) == nothing, words
    seen = await told(asked, words="ridge unheardof")
    for words in (f"ridge {NORTH}", f"ridge {EAST}", "ridge tapir", "ridge okapi"):
        for limit in (2, 50):
            assert await told(asked, words=words, limit=limit) == await told(
                asked, words="ridge unheardof", limit=limit), words
    page = json.loads(seen)["payload"]
    assert {"claim:spot", "claim:called", "intention:spot", "entity:spot", "claim:clear",
            "aggregate:mixed"} <= set(ids(page)) and "claim:withheld" not in ids(page)
    assert "aggregate:mixed" in ids(await found(asked, words="tent"))
    assert NORTH not in seen and EAST not in seen


async def test_the_meaning_of_what_is_withheld_finds_nothing(door, leaves, scenario):
    """A vector is made of all that is stored, so one of a row that is not shown whole is no
    way to it, nor does it take the place of one that is."""
    await _hidden_words(scenario)
    await claim(scenario, "claim:near", content={"text": "Somewhere up there"})
    vectors = {key: bag_of_words("summit") for key in (
        "claim:spot", "claim:withheld", "aggregate:mixed", "entity:spot", "intention:spot")}
    async with scenario.engine.begin() as conn:
        for key, vector in {**vectors, "claim:near": bag_of_words("summit view")}.items():
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.graph_id == key).values(embedding=vector, embedding_model=MODEL))
    for one in (door, leaves):
        _searches(one)
        for limit in (1, 50):
            assert ids(await found(one, words="summit", limit=limit)) == ["claim:near"]


async def test_an_address_is_found_by_what_is_shown_of_it(door, scenario):
    await row(scenario, "fetched_pages", "item:page", conversation_id=ROOM,
              url="https://site.example/menu?key=s3cr3t", blob_key="blob/page",
              fetched_at=ago(hours=1), expires_at=NOW, provenance="fetched")
    assert ids(await found(door, words="menu")) == ["item:page"]
    assert await told(door, words="s3cr3t") == await told(door, words="unheardof")


async def test_what_was_said_in_ones_own_direct_room_is_found_by_no_word(door, scenario):
    """Its words stay there, so a word that finds the row would be one of them."""
    for key in ("item:one", "item:two"):
        await message(scenario, key, "I would rather go alone", room=DM_A)
    await talk(scenario, "aggregate:own", "item:one", "item:two", room=DM_A)
    assert await told(door, words="stored text") == await told(door, words="unheardof")
    assert "aggregate:own" in ids(await found(door, ids=["aggregate:own"]))


def _searches(door: Door, *, titles: bool = False, **how: Any) -> FakeQueryEmbedder:
    embedder = FakeQueryEmbedder(**how)
    door.graph.engine._search = QuerySearch(embedder, MODEL, titles)
    return embedder


async def test_the_embedder_is_asked_only_for_somebody_who_is_in_the_unit(door, leaves, scenario):
    """And not for ids alone: what somebody writes goes nowhere before it is known they may ask."""
    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    for one in (door, leaves):
        embedder = _searches(one)
        status, body = await ask(one, unit="signal-group:elsewhere", words="dinner")
        assert (status, body["outcome"]) == (200, "nothing_found")
        await found(one, ids=["claim:shown"])
        assert embedder.calls == []
        await found(one, words="dinner")
        assert embedder.calls == ["dinner"]


async def test_one_person_has_the_embedder_asked_only_as_often_as_their_reads_go_on(
    door, scenario,
):
    """Forty at once wait their turn for it as they do for the database."""
    under_way, most = 0, 0

    class _Slow(FakeQueryEmbedder):
        async def embed_query(self, text: str) -> list[float]:
            nonlocal under_way, most
            under_way += 1
            most = max(most, under_way)
            await asyncio.sleep(0)
            under_way -= 1
            return await super().embed_query(text)

    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    engine = door.graph.engine
    engine._search, engine._turns = QuerySearch(_Slow(), MODEL), ReadTurns(2)
    pages = await asyncio.gather(*(found(door, words="dinner") for _ in range(12)))
    assert [ids(page) for page in pages] == [["claim:shown"]] * 12 and most <= 2


async def test_a_slow_second_search_leaves_what_the_first_found(door, scenario, monkeypatch):
    """Postgres ends it before the time for searching is over, so the connection is never lost;
    and once that is over, another is not even begun. No limit here is one a test stretches."""
    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    _searches(door)
    budget = GraphReadBudget(anchors=8, candidates=8, edges=8, rows=8, seconds=60)

    def everything(held: Any) -> Any:
        return held

    for slow, left in ((True, 2.0), (False, -1.0)):
        async with door.graph.engine.open_member(
            UNIT, A, GraphReadTime(NOW), budget, words="dinner") as read:
            session, by_meaning = read._session, read.by_meaning

            async def late(*args: Any, session=session, by_meaning=by_meaning, slow=slow,
                           left=left) -> Any:
                # A quarter of the budget is for loading, and `left` seconds are for searching.
                session._deadline = (
                    asyncio.get_running_loop().time() + session._budget.seconds / 4 + left)
                with monkeypatch.context() as change:
                    if slow:
                        change.setattr(query_engine_walk, "_searchable", lambda _: (
                            sa.text("(SELECT pg_sleep(8)) IS NOT NULL"),))
                    return await by_meaning(*args)
            read.by_meaning = late
            reached = await find(read, words="dinner", shown=everything, ids=(), places=8)
            assert (list(reached.ways), set(reached.unread)) == (["claim:shown"], {"meaning"})
            opened = await read.open_rows(("claim:shown",))
            assert [one.graph_id for one in opened.values] == ["claim:shown"]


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
