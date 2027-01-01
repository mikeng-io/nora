"""The situations of a unit as a member and an MCP client read them, on real Postgres through the
door (docs/design/api/contracts.md «Reading»): what the list leaves out and a query finds, what
each tells, and that nothing in an answer tells of a row that is kept back."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import Any

import pytest

from nora.domain.api import Caller, CallerKind, decode_cursor
from nora.domain.identity import room_handle
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.managed import CheckResult, Verdict
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.memory import holdings_route, situations_route
from nora.memory.app import situations
from nora.memory.domain.holdings import LINES_PER_ROW
from nora.memory.domain.query_engine import LINKS_UNREAD, GraphReadResult
from nora.memory.domain.situations import SituationPlace, SituationsAsked
from nora.web.v1 import build_door
from tests.infra.test_graph_holdings import NOW, ago, claim, edge, forget, intention
from tests.infra.test_graph_holdings_lines import _bulk
from tests.infra.test_graph_threads import (
    CANARY,
    DM_A,
    DM_B,
    GROUP_KEY,
    A,
    B,
    _Bindings,
    _Graph,
    _label,
    _screen,
    said_in,
)
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_plan_places import POINT
from tests.infra.test_retrieval_scope import OTHER_ROOM, UNIT
from tests.web.outside_door import HEADERS, OF_A_POINT, WHERE, client_of, outside

LIST = f"/v1/graph/situations?unit={UNIT}"
LONG_AGO = ago(days=40)


def from_(*rooms: str) -> Any:
    """The sources of a row that was written in the group and rests on words of `rooms`."""
    return Lineage.of({ROW: tuple(message(said_in(room)) for room in rooms)}).to_json()


@dataclass
class Doors:
    """What each reader is answered: A and B by their own session, and A's MCP client."""

    clients: dict[str, Any]
    graph: _Graph

    async def ask(self, path: str, who: str = A, body: Any = None) -> tuple[int, Any]:
        client = self.clients[who]
        async with (client.get(path, headers=HEADERS) if body is None else client.post(
                "/v1/graph/queries", headers=HEADERS,
                json={"collection": "situations", "unit": UNIT, **body})) as resp:
            return resp.status, await resp.json()

    async def page(self, who: str = A, more: str = "", **body: Any) -> Any:
        status, answer = await self.ask(LIST + more, who, body or None)
        assert (status, answer["outcome"]) == (200, "ok"), answer
        return answer["payload"]

    async def ids(self, who: str = A, more: str = "", **body: Any) -> list[str]:
        return [item["id"] for item in (await self.page(who, more, **body))["items"]]

    async def one(self, key: str, who: str = A) -> Any:
        status, answer = await self.ask(f"/v1/graph/situations/{key}", who)
        assert status == 200, answer
        return answer["payload"]


async def _doors(scenario: Any, aiohttp_client: Any, engine: Any = None, *,
                 place_ids: Any = None) -> Doors:
    graph = _Graph(scenario)
    held = engine(graph.engine) if engine else graph.engine
    routes = [route(graph=held, bindings=_Bindings(), viewer_access=graph.ask, screen=_screen(),
                    room_label=_label, read_timeout=60)  # the answer is tested, not its speed
              for route in (holdings_route, partial(situations_route, place_ids=place_ids))]

    async def own(person: str) -> Any:
        async def identify(_token: str) -> Caller:
            return Caller(CallerKind.PERSON, person_id=person)
        return await aiohttp_client(build_door(
            routes=routes, identify=identify, record=lambda *_: None, trace_id=lambda: None))

    mcp = await outside(aiohttp_client, A, routes=routes)
    assert client_of(A).kind is CallerKind.MCP
    return Doors({A: await own(A), B: await own(B), "mcp": mcp._client}, graph)


@pytest.fixture
async def doors(scenario: Any, aiohttp_client: Any) -> Doors:
    return await _doors(scenario, aiohttp_client)


async def _dinner(scenario: Any) -> str:
    """A plan with all that a situation can tell, citing a line that everybody in the group read."""
    await scenario.item("said-dinner", "Shall we eat on Friday?", person=B, origin_room=GROUP_KEY,
                        exposure="external", at=ago(hours=3))
    key = await claim(
        scenario, "claim:dinner", title="Dinner on Friday", summary="No table is booked yet.",
        content={"text": "Ada and Ben eat together on Friday at the harbour."}, sort="plan",
        valid_from=NOW + timedelta(days=2), valid_to=NOW + timedelta(days=3),
        part_of_day="evening", due=(NOW + timedelta(days=1)).date(), owed_by=B, owed_to=A,
        identities=[A, B])
    await edge(scenario, key, "said-dinner", "cites")
    await intention(scenario, "intention:book", content="Remind Ben to book the table.")
    await edge(scenario, "intention:book", key)
    return key


async def test_a_situation_tells_its_words_its_days_who_owes_it_and_what_it_rests_on(
    doors: Doors, scenario: Any,
) -> None:
    key = await _dinner(scenario)
    [item] = (await doors.page())["items"]
    assert {name: item[name] for name in (
        "id", "unit", "text", "title", "summary", "sort", "part_of_day", "due", "confidence",
        "reasoning", "evidence", "quiet", "about")} == {
        "id": key, "unit": UNIT, "text": "Ada and Ben eat together on Friday at the harbour.",
        "title": "Dinner on Friday", "summary": "No table is booked yet.", "sort": "plan",
        "part_of_day": "evening", "due": (NOW + timedelta(days=1)).date().isoformat(),
        "confidence": "high", "reasoning": "told", "evidence": ["said-dinner"], "quiet": False,
        "about": []}
    assert (item["since"] is None, item["until"] is None) == (False, False)
    assert (item["owed"]["by"]["id"], item["owed"]["to"]["id"]) == (B, A)
    assert {person["id"] for person in item["people"]} == {A, B}
    assert item["intentions"] == [
        {"id": "intention:book", "text": "Remind Ben to book the table."}]
    assert item["room"] == {"id": room_handle(GROUP_KEY), "name": "Friday crew"}
    assert await doors.one(key) == item
    # Its id and its evidence lead on in the holdings.
    for held in (key, *item["evidence"]):
        status, body = await doors.ask(f"/v1/graph/holdings/{held}")
        assert (status, body["outcome"], body["payload"]["id"]) == (200, "ok", held)


async def _quiet_world(scenario: Any) -> None:
    await claim(scenario, "claim:film", title="Which film", sort="question", at=LONG_AGO,
                content={"text": "Nobody chose a film for the lighthouse evening."})
    await claim(scenario, "claim:boat", title="The boat", sort="ongoing", at=ago(days=2),
                content={"text": "The boat lies at the lighthouse for its repair."})
    await claim(scenario, "claim:over", title="Lunch at the lighthouse", sort="plan",
                at=ago(days=3), valid_to=ago(days=1))
    await claim(scenario, "claim:closed", title="The lighthouse key", sort="question",
                state="retired")


#: A row written in the group that holds what came from where A is not, so only its sources say so.
def _derived(room: str) -> dict[str, Any]:
    return {"lineage": from_(room), "identities": [A, B]}


async def _hide(scenario: Any, visible: str) -> None:
    """More newer rows than a page holds, each kept from A another way, and linked to `visible`."""
    same = {"content": {"text": "A hidden word of the lighthouse evening."}, "sort": "question",
            "title": "Hidden lighthouse"}
    hidden = [
        *[await claim(scenario, f"claim:hidden-{n}", at=ago(minutes=n + 1), **same,
                      **_derived(OTHER_ROOM if n % 2 else DM_B)) for n in range(6)],
        await claim(scenario, "claim:hidden-chat", room=DM_B, **same),
        await claim(scenario, "claim:hidden-room", room=OTHER_ROOM, **same),
        await claim(scenario, "claim:hidden-inside", exposure="internal", **same),
        await claim(scenario, "claim:hidden-forgotten", **same),
    ]
    await forget(scenario, "claim:hidden-forgotten")
    await scenario.item("hidden-line", "A hidden line", room=OTHER_ROOM, person=B,
                        origin_room=said_in(OTHER_ROOM), exposure="external", at=ago(hours=2))
    await edge(scenario, visible, "hidden-line", "cites")
    await intention(scenario, "intention:hidden", **_derived(OTHER_ROOM))
    await edge(scenario, "intention:hidden", visible)
    await _hidden_edge(scenario, "claim:unlinked", "entity:lighthouse")
    for key in hidden:
        await edge(scenario, key, visible, "draws_on")
        await edge(scenario, key, "entity:lighthouse", "about")


async def _lighthouse(scenario: Any, *about: str) -> None:
    await scenario.entity("entity:lighthouse", exposure="external", origin_room=GROUP_KEY,
                          lineage=from_(GROUP_KEY.split(":", 1)[1]))
    for key in about:
        await edge(scenario, key, "entity:lighthouse", "about")


async def test_quiet_ones_are_found_by_a_query_alone_and_hidden_ones_never(
    doors: Doors, scenario: Any,
) -> None:
    await _quiet_world(scenario)
    await _lighthouse(scenario, "claim:film", "claim:boat")
    await claim(scenario, "claim:chat", room=DM_A, sort="plan", identities=[B], at=ago(days=1),
                content={"text": "The lighthouse, in private."})
    await edge(scenario, "claim:chat", "entity:lighthouse", "about")
    await claim(scenario, "claim:unlinked", sort="ongoing", at=ago(days=9))
    # What is of a private chat is there for the person, and not for their MCP client.
    chat = {A: {"claim:chat": False}, "mcp": {}}
    for who in (A, "mcp"):
        assert await doors.ids(who) == [*chat[who], "claim:boat", "claim:unlinked"]
    asks: list[tuple[str, dict[str, Any]]] = [
        ("", {}), ("&limit=1", {}), ("", {"words": "lighthouse"}),
        ("", {"words": "lighthouse", "limit": 1}), ("", {"about": "entity:lighthouse"}),
        ("", {"about": "entity:lighthouse", "limit": 1}), ("", {"about": B})]

    async def answers() -> list[str]:
        return [json.dumps(await doors.page(who, more, **body))
                for who in (A, "mcp") for more, body in asks] + [
                    json.dumps(await doors.one("claim:film", who)) for who in (A, "mcp")]

    for who in (A, "mcp"):
        for body in ({"words": "lighthouse"}, {"about": "entity:lighthouse"}):
            found = {item["id"]: item["quiet"] for item in (await doors.page(who, **body))["items"]}
            assert found == {"claim:film": True, "claim:boat": False, **chat[who]}, (who, body)
    before = await answers()
    await _hide(scenario, "claim:film")
    for one, other in zip(before, await answers(), strict=True):
        assert other == one and "idden" not in other and "unknown" not in other
    # The one positive control: B, who may see them, is told of them by the same questions.
    assert "claim:hidden-0" in await doors.ids(B)
    assert "claim:hidden-0" in await doors.ids(B, words="lighthouse")
    assert {"claim:hidden-0", "claim:unlinked"} <= set(
        await doors.ids(B, about="entity:lighthouse"))
    film = await doors.one("claim:film", B)
    assert (film["quiet"], film["evidence"]) == (False, ["hidden-line"])


async def test_a_page_is_full_and_its_cursor_leads_to_the_rest(doors: Doors, scenario: Any) -> None:
    shown = [await claim(scenario, f"claim:boat-{n}", at=ago(hours=n + 1), sort="ongoing",
                         content={"text": f"Boat number {n} is out."}) for n in range(5)]
    for n in range(60):  # More than are opened at once, and all before the first visible one.
        await claim(scenario, f"claim:kept-back-{n}", at=ago(minutes=30, seconds=n),
                    sort="ongoing", content={"text": "A boat is out."}, **_derived(OTHER_ROOM))
    for who in (A, "mcp"):
        for body in ({}, {"words": "boat"}):
            walked, sizes, cursor = list[str](), list[int](), None
            while True:
                more = f"&limit=2{f'&cursor={cursor}' if cursor else ''}" if not body else ""
                ask = {**body, "limit": 2, **({"cursor": cursor} if cursor else {})} if body else {}
                page = await doors.page(who, more, **ask)
                walked += [item["id"] for item in page["items"]]
                sizes.append(len(page["items"]))
                assert page["complete"] is True
                if (cursor := page["next_cursor"]) is None:
                    break
            assert (sizes, sorted(walked)) == ([2, 2, 1], shown), (who, body)
            assert body or walked == shown
    # One that is only good for another question is a bad request and no page of this one.
    held = (await doors.page(more="&limit=2"))["next_cursor"]
    status, _ = await doors.ask("", body={"words": "boat", "cursor": held})
    assert status == 400


async def test_words_find_by_name_first_and_together_with_whom_it_is_about(
    doors: Doors, scenario: Any,
) -> None:
    await claim(scenario, "claim:mention", at=ago(minutes=5), sort="ongoing", identities=[A],
                content={"text": "The ladder stands beside the greenhouse."})
    await claim(scenario, "claim:named", at=ago(days=2), sort="plan", title="The greenhouse",
                identities=[B], content={"text": "Glass is still missing."})
    await claim(scenario, "claim:else", sort="plan", identities=[B],
                content={"text": "Tickets for the ferry."})
    assert await doors.ids(words="greenhouse") == ["claim:named", "claim:mention"]
    assert await doors.ids(words="greenhouse", about=A) == ["claim:mention"]
    assert await doors.ids(about=B) == ["claim:else", "claim:named"]
    assert await doors.ids(words="submarine") == []
    # Nobody, somebody who cannot be named and a person's own graph id are one answer.
    await claim(scenario, "claim:stranger", sort="plan", identities=["generated-stranger"])
    await scenario.entity(f"{UNIT}:identity:{B}", pointer_kind="identity", pointer_ref=B,
                          exposure="external")
    await edge(scenario, "claim:named", f"{UNIT}:identity:{B}", "about")
    for about in ("entity:none", f"{UNIT}:identity:{B}", "generated-stranger"):
        assert await doors.ids(about=about) == [], about
    assert (await doors.one("claim:named"))["about"] == []


async def _hidden_edge(scenario: Any, source: str, target: str) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:hidden:{source}:{target}", "unit": UNIT, "kind": "edge", "basis": "inferred",
        "reasoning": "told", "confidence": "high", "state": "live", "exposure": "external",
        "writer": "fixture", "type": "about", "src_id": source, "dst_id": target,
        "asserted_at": NOW, "origin_room": GROUP_KEY, "lineage": from_(OTHER_ROOM)})


async def test_a_link_or_a_thing_the_reader_may_not_see_finds_and_tells_nothing(
    doors: Doors, scenario: Any,
) -> None:
    await _lighthouse(scenario)
    await scenario.entity("entity:secret", exposure="external", origin_room=GROUP_KEY,
                          lineage=from_(OTHER_ROOM))
    await claim(scenario, "claim:boat", sort="ongoing")
    await _hidden_edge(scenario, "claim:boat", "entity:lighthouse")
    await edge(scenario, "claim:boat", "entity:secret", "about")
    for thing in ("entity:lighthouse", "entity:secret"):
        assert await doors.ids(B, about=thing) == ["claim:boat"]
        assert await doors.ids(about=thing) == [] == await doors.ids("mcp", about=thing)
    assert set((await doors.one("claim:boat", B))["about"]) == {
        "entity:lighthouse", "entity:secret"}
    assert (await doors.one("claim:boat"))["about"] == []


async def test_how_rare_a_word_is_in_a_hidden_situation_moves_nothing_in_the_order(
    doors: Doors, scenario: Any,
) -> None:
    await claim(scenario, "claim:lantern", sort="ongoing", at=ago(days=3),
                content={"text": "A lantern stands there."})
    for n in range(3):
        await claim(scenario, f"claim:anchor-{n}", sort="ongoing",
                    content={"text": "An anchor lies there."})
    asked = {"words": "lantern anchor"}
    before = [await doors.ids(who, **asked) for who in (A, "mcp")]
    assert before[0][0] == "claim:lantern", "the rarer word comes first"
    for n in range(12):
        await claim(scenario, f"claim:hidden-{n}", sort="ongoing",
                    content={"text": "A lantern stands there."}, **_derived(OTHER_ROOM))
    assert [await doors.ids(who, **asked) for who in (A, "mcp")] == before
    assert (await doors.ids(B, **asked))[0].startswith("claim:anchor"), "B is shown all of them"


def _score(cursor: str) -> Any:
    place = decode_cursor(cursor)
    return {part: place[part] for part in ("n", "s", "t", "i")}


async def test_words_never_tell_of_a_coordinate_that_is_masked(doors: Doors, scenario: Any) -> None:
    await claim(scenario, "claim:boat", sort="ongoing", at=ago(days=2), title="The boat",
                summary=f"It is still at {WHERE}.",
                content={"text": f"The lantern boat lies at {WHERE} tonight."})
    await claim(scenario, "claim:other", sort="ongoing", content={"text": "A boat is for sale."})
    # Nor does a talk that holds the point, in which the search of the graph weighs its words.
    await scenario.exchange("talk-point", f"We are at {WHERE}", origin_room=GROUP_KEY,
                            exposure="external", at=ago(hours=5))
    lat, lng = WHERE.split(", ")
    for who in (A, "mcp"):
        for part in (lat, lng, WHERE, lat.split(".")[1]):
            assert await doors.ids(who, words=part) == [], (who, part)
        for words in ("boat", "lantern"):
            shown = {item["id"]: item["text"] for item in (
                await doors.page(who, words=words))["items"]}
            assert shown["claim:boat"] == (
                "The lantern boat lies at [location withheld] tonight."), (who, words)
        # The right number beside a word changes neither what is found, its order nor its weight.
        right, wrong = [await doors.page(who, words=f"boat {guess}", limit=1)
                        for guess in (lat, "55.5555")]
        assert right["items"] == wrong["items"] != []
        assert _score(right["next_cursor"]) == _score(wrong["next_cursor"])


async def test_words_never_find_a_text_that_is_withheld(doors: Doors, scenario: Any) -> None:
    await claim(scenario, "claim:canary", sort="plan", title="Greenhouse keys",
                summary="The ferry waits.", content={"text": f"The submarine holds {CANARY}"})
    await claim(scenario, "claim:half", sort="plan", title=f"Periscope {CANARY}",
                content={"text": "A lantern is lit."})
    for who in (A, "mcp"):
        for words in ("submarine", "greenhouse", "ferry", "periscope", CANARY):
            assert await doors.ids(who, words=words) == [], (who, words)
        assert await doors.ids(who, words="lantern") == ["claim:half"]
        assert set(await doors.ids(who)) == {"claim:canary", "claim:half"}


async def test_words_are_looked_for_among_so_many_and_a_bound_is_no_failed_source(
    doors: Doors, scenario: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for n in range(4):
        await claim(scenario, f"claim:boat-{n}", at=ago(hours=n + 1), sort="ongoing",
                    content={"text": "A boat is out."})
    monkeypatch.setattr(situations, "_SEARCHED", 3)
    _, body = await doors.ask("", body={"words": "boat"})
    assert [item["id"] for item in body["payload"]["items"]] == [
        f"claim:boat-{n}" for n in range(3)]
    assert (body["payload"]["complete"], body["from"]["failed"]) == (False, [])


async def test_more_evidence_than_a_row_carries_is_a_bound_and_no_failed_source(
    doors: Doors, scenario: Any,
) -> None:
    await claim(scenario, "claim:long", sort="ongoing")
    for n in range(LINES_PER_ROW + 1):
        await claim(scenario, f"claim:cited-{n}", part="fact", identities=[A])
        await edge(scenario, "claim:long", f"claim:cited-{n}", "cites")
    for path in (LIST, "/v1/graph/situations/claim:long"):
        status, body = await doors.ask(path)
        payload = body["payload"]
        item = payload["items"][0] if "items" in payload else payload
        assert (status, len(item["evidence"])) == (200, LINES_PER_ROW)
        assert (body["from"]["complete"], body["from"]["failed"]) == (False, []), path
    assert (await doors.page())["complete"] is False


async def test_a_plan_tells_its_places_and_a_client_neither_which_is_saved_nor_a_point(
    scenario: Any, aiohttp_client: Any,
) -> None:
    async def told(viewer: str, keys: Any) -> dict[tuple[str, str], str]:
        return {key: "saved-hall" for key in keys if viewer == A and key == ("", "hall")}

    doors = await _doors(scenario, aiohttp_client, place_ids=told)
    await claim(scenario, "claim:dinner", sort="plan", places=[
        {"name": "Cedar Hall", "town": "Kyoto", "looked_up": True, "point": list(POINT)},
        {"name": "The hall", "place": "hall", "town": "Kyoto", "point": list(POINT)},
        {"name": "Ben's", "circle": "not theirs", "place": "home"}, {"name": f"At {WHERE}"}])
    public = {"name": "Cedar Hall", "words": "Cedar Hall Kyoto"}
    [item] = (await doors.page())["items"]
    assert item["places"] == [
        {**public, "id": None, "point": {"lat": POINT[0], "lng": POINT[1]}},
        {"id": "saved-hall", "name": "The hall", "words": None, "point": None},
        {"id": None, "name": "Ben's", "words": None, "point": None},
        {"id": None, "name": "At [location withheld]", "words": None, "point": None}]
    [item] = (await doors.page("mcp"))["items"]
    assert item["places"] == [
        public, {"name": "The hall", "words": None}, {"name": "Ben's", "words": None},
        {"name": "At [location withheld]", "words": None}]


async def test_an_id_no_row_can_have_is_nothing_found_and_no_failure(doors: Doors) -> None:
    for who in (A, "mcp"):
        for key in ("%00", "claim%00", "claim%C2%85x"):
            status, body = await doors.ask(f"/v1/graph/situations/{key}", who)
            assert (status, body["outcome"]) == (200, "nothing_found"), (who, key)
    for key in ("a\x00", "a\ud800"):
        cursor = replace(SituationPlace("a", NOW), graph_id=key).cursor(
            SituationsAsked().tag(UNIT))
        assert (await doors.ask(f"{LIST}&cursor={cursor}"))[0] == 400


async def test_a_private_chat_is_never_named_as_the_room(doors: Doors, scenario: Any) -> None:
    chat = said_in(DM_A)
    platform, _, ref = chat.partition(":")
    await claim(scenario, "claim:chat", room=DM_A, sort="plan")
    doors.graph.scopes[A] = replace(
        doors.graph.scopes[A], rooms=doors.graph.scopes[A].rooms | {(platform, ref)})
    assert (await doors.one("claim:chat"))["room"] is None


async def test_a_thing_is_found_by_any_version_of_it_and_told_by_the_newest(
    doors: Doors, scenario: Any,
) -> None:
    here = {"exposure": "external", "origin_room": GROUP_KEY,
            "lineage": from_(GROUP_KEY.split(":", 1)[1])}
    await scenario.entity("entity:old", **{**here, "state": "merged"})
    await scenario.entity("entity:new", **here)
    await edge(scenario, "entity:old", "entity:new", "merged_into")
    await claim(scenario, "claim:about-old", sort="ongoing")
    await edge(scenario, "claim:about-old", "entity:old", "about")
    for thing in ("entity:old", "entity:new"):
        [item] = (await doors.page(about=thing))["items"]
        assert (item["id"], item["about"]) == ("claim:about-old", ["entity:new"])


async def test_an_open_intention_or_a_word_about_a_part_keeps_a_situation_in_the_list(
    doors: Doors, scenario: Any,
) -> None:
    for key in ("held", "ended", "part", "silent"):
        await claim(scenario, f"claim:{key}", sort="ongoing", at=LONG_AGO)
    await intention(scenario, "intention:open")
    await intention(scenario, "intention:ended", state="ended")
    await edge(scenario, "intention:open", "claim:held")
    await edge(scenario, "intention:ended", "claim:ended")
    await claim(scenario, "claim:news", sort="question")
    await edge(scenario, "claim:news", "claim:part", "draws_on")
    assert set(await doors.ids()) == {"claim:held", "claim:part", "claim:news"}
    for key in ("held", "ended"):
        shown = await doors.one(f"claim:{key}")
        assert [one["id"] for one in shown["intentions"]] == (
            ["intention:open"] if key == "held" else []), key


async def test_what_ended_is_hidden_or_is_no_situation_is_nothing_found(
    doors: Doors, scenario: Any,
) -> None:
    await _quiet_world(scenario)
    await claim(scenario, "claim:other", room=OTHER_ROOM, sort="plan")
    await claim(scenario, "claim:kept", sort="plan", **_derived(DM_B))
    await claim(scenario, "claim:fact", part="fact", identities=[A])
    await intention(scenario, "intention:mine")
    answers = []
    for key in ("claim:over", "claim:closed", "claim:other", "claim:kept", "claim:fact",
                "intention:mine", "claim:never"):
        status, body = await doors.ask(f"/v1/graph/situations/{key}")
        answers.append((status, {**body, "when": None, "trace": None}))
    assert answers[0][1]["outcome"] == "nothing_found" and answers.count(answers[0]) == 7
    assert (await doors.one("claim:other", B))["id"] == "claim:other"
    # A unit that is not theirs, and a room that is not shared with them, read alike.
    for path in (LIST.replace(UNIT, "another-unit"), *(
            f"{LIST}&room={room_handle(said_in(room))}" for room in (OTHER_ROOM, DM_A, DM_B))):
        for who in (A, "mcp"):
            assert (await doors.ask(path, who))[1]["outcome"] == "nothing_found", (who, path)


async def test_a_shared_room_gives_its_own_situations_alone(doors: Doors, scenario: Any) -> None:
    await claim(scenario, "claim:here", sort="plan")
    await claim(scenario, "claim:roomless", room=None, sort="plan", **_derived(
        GROUP_KEY.split(":", 1)[1]))
    await claim(scenario, "claim:chat", room=DM_A, sort="plan")
    assert set(await doors.ids()) == {"claim:here", "claim:roomless", "claim:chat"}
    more = f"&room={room_handle(GROUP_KEY)}"
    assert await doors.ids(more=more) == ["claim:here"] == await doors.ids("mcp", more)


async def test_an_mcp_client_is_told_nothing_from_a_private_chat_of_a_place_or_that_has_ended(
    doors: Doors, scenario: Any,
) -> None:
    key = await _dinner(scenario)
    await scenario.graph.create(CLAIM, {
        "id": "claim:point", "unit": UNIT, "kind": "claim", "basis": "inferred",
        "reasoning": "told", "confidence": "high", "part": "situation", "state": "live",
        "writer": "fixture", "exposure": "external", "origin_room": GROUP_KEY, "sort": "ongoing",
        "asserted_at": NOW, "content": {"text": f"The boat lies at {WHERE}"}})
    await claim(scenario, "claim:chat", room=DM_A, sort="plan")
    await claim(scenario, "claim:from-chat", sort="plan", lineage=from_(DM_A))
    await claim(scenario, "claim:place", sort="ongoing", exposure="location")
    await claim(scenario, "claim:trait-of-b", part="trait", identities=[B])
    await scenario.item("said-in-chat", "Said in private", room=DM_A, person=A, dm=True,
                        origin_room=said_in(DM_A), platform=said_in(DM_A).split(":")[0],
                        exposure="external", at=ago(hours=2))
    await edge(scenario, key, "said-in-chat", "cites")
    await intention(scenario, "intention:chat", room=DM_A)
    await intention(scenario, "intention:over", state="ended")
    for plan in ("intention:chat", "intention:over"):
        await edge(scenario, plan, key)
    own = {item["id"]: item for item in (await doors.page())["items"]}
    told = {item["id"]: item for item in (await doors.page("mcp"))["items"]}
    # The positive control: the person's own session is told what is their own.
    assert {"claim:chat", "claim:from-chat"} <= set(own) - set(told)
    assert own[key]["evidence"] == ["said-dinner", "said-in-chat"]
    assert {one["id"] for one in own[key]["intentions"]} == {"intention:book", "intention:chat"}
    assert set(told) == {key, "claim:point"}
    assert told[key]["evidence"] == ["said-dinner"]
    assert [one["id"] for one in told[key]["intentions"]] == ["intention:book"]
    found = json.dumps([
        told, await doors.page("mcp", about=A), await doors.page("mcp", words="boat")])
    assert not [part for part in (*OF_A_POINT, "trait-of-b", "chat") if part in found]
    assert "[location withheld]" in found
    for hidden in ("claim:chat", "claim:from-chat", "claim:place", "claim:trait-of-b"):
        _, body = await doors.ask(f"/v1/graph/situations/{hidden}", "mcp")
        assert body["outcome"] == "nothing_found", hidden


async def test_words_that_may_not_be_told_take_every_word_of_theirs_along(
    doors: Doors, scenario: Any,
) -> None:
    await claim(scenario, "claim:canary", sort="plan", title="A title", summary="A summary",
                content={"text": f"Holds {CANARY}"})
    [item] = (await doors.page())["items"]
    assert (item["text"], item["title"], item["summary"], item["sort"]) == (None,) * 4


@pytest.mark.parametrize("body", [
    {}, {"words": "  "}, {"words": ""}, {"about": " "}, {"words": "a\x00b"}, {"words": 3},
    {"words": "boat", "quiet": True}, {"words": "x" * 2001}])
async def test_a_query_without_words_or_a_subject_is_a_wrong_use(
    doors: Doors, body: dict[str, Any],
) -> None:
    async with doors.clients[A].post("/v1/graph/queries", headers=HEADERS, json={
            "collection": "situations", "unit": UNIT, **body}) as resp:
        assert resp.status == 400


class _Faulty:
    """The member engine, one operation of whose reads answers `result` instead."""

    def __init__(self, engine: Any, operation: str, result: GraphReadResult[Any]) -> None:
        self.engine, self.operation, self.result = engine, operation, result

    @asynccontextmanager
    async def open_member(self, *args: Any, **how: Any) -> AsyncIterator[Any]:
        async with self.engine.open_member(*args, **how) as read:
            yield _FaultyRead(read, self)


class _FaultyRead:
    def __init__(self, read: Any, fault: _Faulty) -> None:
        self._read, self._fault = read, fault

    def __getattr__(self, name: str) -> Any:
        if name != self._fault.operation:
            return getattr(self._read, name)

        result = self._fault.result
        if name == "open_situations":
            async def steps(**_how: Any) -> AsyncIterator[Any]:
                yield result
            return steps

        async def answer(*_args: Any, **_how: Any) -> Any:
            return (result, {}) if name == "edge_batch" else result
        return answer


async def test_a_clearance_that_cannot_be_asked_is_unavailable_and_never_empty(
    doors: Doors, scenario: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _dinner(scenario)
    asks: tuple[tuple[str, Any], ...] = (
        (LIST, None), ("/v1/graph/situations/claim:dinner", None), ("", {"words": "dinner"}),
        ("", {"about": A}))
    for who in (A, "mcp"):
        for path, body in asks:
            assert (await doors.ask(path, who, body))[0] == 200
    opened, scopes = doors.graph.engine._access.of_oneself, dict(doors.graph.scopes)

    async def away(*_args: Any) -> Any:
        raise TimeoutError("clearance is away")

    async def all_unavailable() -> None:
        for who in (A, "mcp"):
            for path, body in asks:
                status, answer = await doors.ask(path, who, body)
                assert (status, answer["outcome"], answer["payload"]) == (
                    503, "unavailable", None), (who, path, body)

    monkeypatch.setattr(doors.graph.engine._access, "of_oneself", away)
    await all_unavailable()
    monkeypatch.setattr(doors.graph.engine._access, "of_oneself", opened)
    doors.graph.scopes[A] = CheckResult(Verdict.UNAVAILABLE)  # type: ignore[assignment]
    await all_unavailable()
    doors.graph.scopes.update(scopes)
    assert (await doors.ask(LIST))[0] == 200


@pytest.mark.parametrize("operation", [
    "open_situations", "open_rows", "edge_batch", "holding_lines", "current"])
async def test_a_failed_read_is_unavailable_and_one_row_unread_is_partial_with_its_cause(
    scenario: Any, aiohttp_client: Any, operation: str,
) -> None:
    await _dinner(scenario)
    failed = await _doors(scenario, aiohttp_client, lambda engine: _Faulty(
        engine, operation, GraphReadResult("unavailable", cause="statement_failed")))
    assert (await failed.ask(LIST))[1]["outcome"] == "unavailable"
    unread = await _doors(scenario, aiohttp_client, lambda engine: _Faulty(
        engine, operation, GraphReadResult("unavailable", cause=LINKS_UNREAD)))
    _, body = await unread.ask(LIST)
    assert (body["outcome"], body["payload"]["complete"], body["payload"]["next_cursor"]) == (
        "ok", False, None)
    assert (body["from"]["complete"], body["from"]["failed"]) == (False, ["graph.situations"])
    if operation == "open_rows":  # Whether the one that is asked for exists is not known.
        assert (await unread.ask("/v1/graph/situations/claim:dinner"))[1][
            "outcome"] == "unavailable"


async def test_a_page_whose_rows_have_very_many_hidden_links_is_answered(
    doors: Doors, scenario: Any,
) -> None:
    """20 situations of 300 links each to what A may not see: more ends than one step admits."""
    shown = [f"claim:shown-{n:02}" for n in range(20)]
    hidden = [f"claim:hidden-{n:04}" for n in range(300 * len(shown))]
    await _bulk(scenario, [
        *({"id": key, "sort": "plan", "asserted_at": ago(hours=1)} for key in shown),
        *({"id": key, "sort": "plan", "asserted_at": ago(days=200),
           "origin_room": said_in(OTHER_ROOM)} for key in hidden),
    ], [(shown[n % len(shown)], key) for n, key in enumerate(hidden)], "cites")
    page = await doors.page()
    assert {item["id"] for item in page["items"]} == set(shown)
    assert page["complete"] is True


async def test_words_that_could_not_be_cut_are_unavailable(
    scenario: Any, aiohttp_client: Any,
) -> None:
    await _dinner(scenario)
    for values in ((), (frozenset({"dinner"}),)):
        failed = await _doors(scenario, aiohttp_client, lambda engine, values=values: _Faulty(
            engine, "cut_words", GraphReadResult("unavailable", values, cause="statement_failed")))
        assert (await failed.ask("", body={"words": "dinner"}))[1]["outcome"] == "unavailable"


async def test_access_that_changes_while_it_is_read_makes_it_unavailable(
    doors: Doors, scenario: Any,
) -> None:
    await _dinner(scenario)
    doors.graph.calls, doors.graph.change_on = 0, 2
    assert (await doors.ask(LIST))[1]["outcome"] == "unavailable"


async def test_a_revision_is_told_once_with_what_hangs_on_the_versions_before(
    doors: Doors, scenario: Any,
) -> None:
    await claim(scenario, "claim:trip-1", sort="plan", at=LONG_AGO, state="superseded")
    await claim(scenario, "claim:trip", sort="plan", at=LONG_AGO, replaces="claim:trip-1")
    await intention(scenario, "intention:pack")
    await edge(scenario, "intention:pack", "claim:trip-1")
    [item] = (await doors.page())["items"]
    assert (item["id"], [one["id"] for one in item["intentions"]]) == (
        "claim:trip", ["intention:pack"])
    assert (await doors.ask("/v1/graph/situations/claim:trip-1"))[1]["outcome"] == "nothing_found"
