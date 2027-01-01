"""Holdings' lines and reach: lines counted once admitted, a page of many lines, ends that are
gone, the people a row names, the unit an id is found in, and a location row's room."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, REGISTRY
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters import query_engine_holdings as holdings_engine
from nora.memory.domain.holdings import LINES_PER_PAGE, LINES_PER_ROW
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.policy import Conversation, Policy
from tests.infra.managed_member_access import Circles
from tests.infra.test_graph_holdings import (
    NOW,
    _iso,
    ago,
    claim,
    edge,
    intention,
    make_door,
)
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_query import found
from tests.infra.test_graph_threads import A, B, _Bindings
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

OTHER_UNIT, AWAY = "zz-holdings-unit", "holdings-away"


async def _bulk(scenario: Any, claims: list[dict[str, Any]], edges: list[tuple[str, str]],
                type_: str = "draws_on") -> None:
    """Situations in the group room and edges between them, in a few statements."""
    rows = [{
        "unit": UNIT, "kind": "claim", "basis": "inferred", "reasoning": "told",
        "confidence": "high", "part": "situation", "state": "live", "writer": "fixture",
        "exposure": "external", "origin_room": f"signal:{ROOM}", **row,
        "content": {"text": row["id"]},
    } for row in claims]
    links = [{
        "id": f"edge:{source}:{target}", "unit": UNIT, "kind": "edge", "basis": "computed",
        "state": "live", "exposure": "external", "writer": "fixture", "type": type_,
        "src_id": source, "dst_id": target, "asserted_at": NOW,
    } for source, target in edges]
    async with scenario.engine.begin() as conn:
        for table, kind, values in ((CLAIM, "claim", rows), (EDGE, "edge", links)):
            for start in range(0, len(values), 1000):
                piece = values[start:start + 1000]
                await conn.execute(sa.insert(REGISTRY), [
                    {"id": row["id"], "unit": UNIT, "kind": kind, "table_name": kind}
                    for row in piece])
                await conn.execute(sa.insert(table), piece)
                if start == 0:
                    # The history trigger keeps the plan it made while its table was near empty,
                    # and reads the table whole for every row, until its counts change.
                    await conn.exec_driver_sql("ANALYZE row_history")
        # A bulk load leaves the planner's counts behind; a live database's are kept current.
        await conn.exec_driver_sql(
            "ANALYZE edge, claim, messages, graph_restore_revocation, graph_claim_revocation")


async def _targets(scenario: Any, count: int) -> list[str]:
    """`count` visible situations before any window, so they come as line ends only."""
    keys = [f"claim:end-{n:02}" for n in range(count)]
    await _bulk(scenario, [{"id": key, "asserted_at": ago(days=200)} for key in keys], [])
    return keys


async def test_an_edge_to_a_hidden_row_never_makes_a_full_row_partial(door, scenario):
    """64 lines a row may carry; a 65th edge the viewer may not see changes no byte."""
    plan = await intention(scenario, "intention:full", at=ago(hours=1))
    for target in await _targets(scenario, 64):
        await edge(scenario, plan, target, "draws_on")
    before = await door.bytes_of(until=_iso(NOW))
    hidden = await claim(scenario, "claim:hidden-end", room=OTHER_ROOM, at=ago(days=200))
    await edge(scenario, plan, hidden, "draws_on")
    assert await door.bytes_of(until=_iso(NOW)) == before
    page = await door.payload(until=_iso(NOW))
    assert page["complete"] is True and len(page["items"][0]["lines"]) == 64


async def test_a_row_with_more_admitted_lines_than_it_may_carry_is_partial(door, scenario):
    plan = await intention(scenario, "intention:over", at=ago(hours=1))
    for target in await _targets(scenario, 65):
        await edge(scenario, plan, target, "draws_on")
    page = await door.payload(until=_iso(NOW))
    assert page["complete"] is False and len(page["items"][0]["lines"]) == 64


async def test_very_many_hidden_ends_never_make_a_row_partial(door, scenario, monkeypatch):
    """150 links to what the viewer may not see, all before the three to what they may, where 65 at
    most are looked at together: the list and a query give the three, and say nothing of a limit."""
    plan = await claim(scenario, "claim:many-hidden", at=ago(hours=1))
    targets = await _targets(scenario, 3)
    for target in targets:
        await edge(scenario, plan, target, "draws_on")
    monkeypatch.setattr(holdings_engine, "LINES_EXAMINED_PER_ROW", 65)
    before = await door.bytes_of(until=_iso(NOW)), await found(door, ids=[plan])
    hidden = [f"claim:a-hidden-{n:03}" for n in range(150)]
    await _bulk(scenario, [
        {"id": key, "asserted_at": ago(days=200), "origin_room": f"signal:{OTHER_ROOM}"}
        for key in hidden], [(plan, key) for key in hidden])
    assert (await door.bytes_of(until=_iso(NOW)), await found(door, ids=[plan])) == before
    assert [line["to"] for line in before[1]["items"][0]["lines"]] == targets
    assert (before[1]["complete"], before[1]["limits"]) == (True, [])


async def test_lines_that_were_not_read_are_named_by_every_list_and_by_id(
    door, scenario, monkeypatch,
):
    """An answer that lacks them never passes for a whole one, nor for one that says not why."""
    plan = await intention(scenario, "intention:unread", at=ago(hours=1))
    window = {"until": _iso(NOW)}
    asks: tuple[tuple[str, dict[str, Any]], ...] = (
        ("", window), ("", {"open": "true"}), ("", {"ids": plan}), (f"/{plan}", {}))

    async def said() -> list[Any]:
        answers = [await door.get(path, **query) for path, query in asks]
        return [(status, body["outcome"], body["from"]["complete"], body["from"]["failed"])
                for status, body in answers]
    assert await said() == [(200, "ok", True, [])] * 4

    async def late(*_: Any) -> Any:
        raise TimeoutError
    monkeypatch.setattr(holdings_engine, "outbound_edge_ids", late)
    assert await said() == [(200, "ok", False, ["graph.holdings.lines"])] * 4


async def test_a_page_of_many_rows_with_40_lines_each_answers_and_stops_at_its_lines(
    door, scenario, monkeypatch,
):
    """850 rows of 40 edges: lines are admitted in source order until the page has its 8,000,
    so the first 200 rows carry theirs, the rows after the cut none, and the page says so."""
    admitted: list[int] = []
    admit = holdings_engine._admitted_lines

    async def counted(session: Any, ids: tuple[str, ...]) -> Any:
        admitted.append(len(ids))
        return await admit(session, ids)

    monkeypatch.setattr(holdings_engine, "_admitted_lines", counted)
    targets = await _targets(scenario, 40)
    sources = [f"claim:many-{n:04}" for n in range(850)]
    await _bulk(scenario, [
        {"id": key, "asserted_at": ago(minutes=1, seconds=n)} for n, key in enumerate(sources)
    ], [(source, target) for source in sources for target in targets])
    status, body = await door.get(limit=1000, until=_iso(NOW))
    assert (status, body["outcome"]) == (200, "ok"), body["from"]
    page = body["payload"]
    assert len(page["items"]) == 850 and page["complete"] is False
    assert [len(item["lines"]) for item in page["items"]] == [40] * 200 + [0] * 650
    assert sum(admitted) <= LINES_PER_PAGE + LINES_PER_ROW + 1, admitted


async def test_no_line_is_drawn_to_a_deleted_source_or_along_a_tombstoned_edge(door, scenario):
    plan = await intention(scenario, "intention:cites", at=ago(hours=1))
    for key in ("msg:kept", "msg:deleted"):
        await scenario.item(key, "Said in the group", room=ROOM, person=A, exposure="external",
                            at=ago(days=200), origin_room=f"signal:{ROOM}")
        await edge(scenario, plan, key, "cites")
    async with scenario.engine.begin() as conn:
        await tombstone_items(conn, MESSAGES, MESSAGES.c.graph_id == "msg:deleted")
    target = await claim(scenario, "claim:along-tombstoned", at=ago(days=200))
    await scenario.graph.create(EDGE, {
        "id": "edge:tombstoned", "unit": UNIT, "kind": "edge", "basis": "computed",
        "state": "tombstoned", "exposure": "external", "writer": "fixture",
        "type": "rests_on", "src_id": plan, "dst_id": target, "asserted_at": NOW,
    })
    page = await door.payload(until=_iso(NOW))
    assert page["items"][0]["lines"] == [{"type": "cites", "to": "msg:kept"}]


class _Names(_Bindings):
    """A merged id resolves to A; a suspended, a held and an unknown person are no one."""

    async def canonical_person(self, person: str) -> str | None:
        if person == "fixture-merged-into-a":
            return A
        return person if person in (A, B, "fixture-suspended", "fixture-held") else None

    async def person(self, person: str) -> Any:
        lifecycle = (PersonLifecycle.SUSPENDED if person == "fixture-suspended"
                     else PersonLifecycle.ACTIVE)
        return ManagedPerson(person, lifecycle, display_name=person[-1].upper())

    async def identity_held(self, person: str) -> bool:
        return person == "fixture-held"


async def test_a_row_names_only_active_people_once_by_their_canonical_id(
    scenario, aiohttp_client,
):
    door = await make_door(scenario, aiohttp_client, names=_Names())
    await intention(scenario, "intention:people", identities=[
        A, "fixture-merged-into-a", "fixture-suspended", "fixture-held", "fixture-unknown"])
    (item,) = (await door.payload(until=_iso(NOW)))["items"]
    assert item["people"] == [{"id": A, "name": "A"}]


def _in_two_units(scenario: Any) -> Any:
    """A is in a room of another unit too."""
    away = Conversation("signal", frozenset({AWAY}), frozenset({A}), primary_id=AWAY,
                        unit=OTHER_UNIT)
    rooms = (*scenario.policy.conversations, away)
    return replace(scenario, policy=replace(scenario.policy, conversations=rooms, _by_id={
        ("signal", room.primary_id): room for room in rooms}))


def _two_units(door: Any) -> None:
    held = door.graph.scopes[A]
    door.graph.scopes[A] = replace(
        held, units=frozenset({UNIT, OTHER_UNIT}), rooms=held.rooms | {("signal", AWAY)},
        room_units={**held.room_units, ("signal", AWAY): OTHER_UNIT})


async def test_by_id_finds_a_row_in_the_second_unit_the_viewer_reads(
    scenario, aiohttp_client,
):
    door = await make_door(_in_two_units(scenario), aiohttp_client)
    key = await claim(scenario, "claim:other-unit", room=AWAY, unit=OTHER_UNIT)
    _two_units(door)
    found = await door.payload(f"/{key}")
    assert (found["id"], found["text"]) == (key, f"Nora's own sentence: {key}")
    assert found["unit"] == OTHER_UNIT


class _Refusing:
    """The member engine, except that one unit cannot be read."""

    def __init__(self, engine: Any, unit: str) -> None:
        self.engine, self.unit = engine, unit

    @asynccontextmanager
    async def open_member(self, unit: str, *args: Any) -> AsyncIterator[Any]:
        if unit == self.unit:
            raise RetrievalUnavailableError("member_access_unavailable")
        async with self.engine.open_member(unit, *args) as read:
            yield read


async def test_by_id_a_unit_not_read_is_unknown_only_where_no_other_unit_holds_it(
    scenario, aiohttp_client,
):
    door = await make_door(_in_two_units(scenario), aiohttp_client,
                           engine=lambda engine: _Refusing(engine, UNIT))
    key = await claim(scenario, "claim:held-elsewhere", room=AWAY, unit=OTHER_UNIT)
    _two_units(door)
    assert (await door.payload(f"/{key}"))["id"] == key
    status, body = await door.get("/claim:held-nowhere")
    assert (status, body["outcome"]) == (503, "unavailable")


async def test_a_location_row_shows_only_where_its_room_has_location_on(
    door, scenario, aiohttp_client,
):
    key = await claim(scenario, "claim:where", exposure="location", lineage=Lineage.of(
        {ROW: (LineageEntry("presence", A),)}).to_json())
    assert key in {item["id"] for item in (await door.payload(until=_iso(NOW)))["items"]}, (
        "one's own whereabouts are one's own to hear")
    key = await claim(scenario, "claim:where-b-was", exposure="location", lineage=Lineage.of(
        {ROW: (LineageEntry("presence", B),)}).to_json())
    assert key not in {item["id"] for item in (await door.payload(until=_iso(NOW)))["items"]}
    rooms = tuple(replace(room, location=True) if room.primary_id == ROOM else room
                  for room in scenario.policy.conversations)
    located = replace(scenario, policy=Policy(
        rooms, _by_id={("signal", room.primary_id): room for room in rooms}))
    shown = await make_door(located, aiohttp_client)
    assert key not in {item["id"] for item in (await shown.payload(until=_iso(NOW)))["items"]}, (
        "B tells nobody where they are")
    shown.graph.access._presence_accounts = Circles({"c": frozenset({A, B})})
    assert key in {item["id"] for item in (await shown.payload(until=_iso(NOW)))["items"]}
