"""A search by day and by person needs no words: what it lists, and whom a private chat asks for."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from collections import Counter
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.room import Room
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message
from nora.domain.managed import AccessUnreadError
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, REGISTRY
from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_BUILD
from nora.memory.adapters import query_engine_matches
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.persons import Life360Membership
from nora.policy import Policy
from tests.infra.test_graph_read_tools import specs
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
)

DAY = {"since": "2026-11-01", "until": "2026-11-01"}
BEFORE = AT - timedelta(days=10)


async def _deed(scenario, key: str) -> None:
    """What she did in `ROOM`, as every stored deed carries it."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="graph_deed"))
        await conn.execute(sa.insert(GRAPH_DEED).values(**{
            "graph_id": key, "unit": UNIT, "pass": key, "pass_id": key,
            "text": "Generated deed", "outcome": "answered",
            "kind": "aggregate", "basis": "computed", "writer": "fixture", "state": "live",
            "origin_room": f"signal:{ROOM}", "exposure": "internal", "occurred_at": AT,
            "asserted_at": AT, "valid_from": AT,
            "lineage": Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json()}))


async def test_a_time_alone_lists_every_kind_of_memory_of_it(scenario):
    await scenario.claim("claim:that-day")
    await scenario.claim("claim:before", asserted_at=BEFORE)
    await scenario.exchange("exchange:that-day")
    await scenario.exchange("exchange:before", at=BEFORE)
    search = specs(scenario)["graph_search"]
    listed = await search(**DAY)
    assert listed["status"] == "ok"
    assert listed["keys"] == [["claim", "claim:that-day"], ["aggregate", "exchange:that-day"]]
    assert (await search(since="2026-10-28", until="2026-10-29"))["status"] == "nothing_found"


async def test_a_person_and_a_time_list_what_is_remembered_of_both(scenario):
    await pointers(scenario)
    await scenario.claim("claim:theirs", identities=[PERSON])
    await scenario.claim("claim:somebody-elses", identities=[OTHER])
    await scenario.claim("claim:theirs-before", identities=[PERSON], asserted_at=BEFORE)
    listed = await specs(scenario)["graph_search"](person="Fixture reader", **DAY)
    assert listed["keys"] == [["claim", "claim:theirs"]]


@pytest.mark.parametrize("asked", ({}, {"kind": "claim"}))
async def test_a_plan_told_before_is_listed_on_its_own_day(scenario, asked):
    await scenario.claim("claim:plan", asserted_at=BEFORE, valid_from=AT)
    await scenario.claim("claim:past", asserted_at=BEFORE, valid_from=BEFORE)
    listed = await specs(scenario)["graph_search"](**asked, **DAY)
    assert listed["keys"] == [["claim", "claim:plan"]]


async def test_a_stay_begun_the_evening_before_is_listed_on_the_day_it_lasted_into(scenario):
    scenario.policy = Policy(tuple(
        replace(room, location=True) for room in scenario.policy.rooms()))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),))
    whose = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json()
    began, ended = AT - timedelta(hours=26), AT
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=int(AT.timestamp() * 1000), detail={}).returning(ROLLUP_BUILD.c.id))
        for key, end in (("stay:lasting", ended), ("stay:over", began + timedelta(hours=1))):
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="aggregate", table_name="presence_stays"))
            await conn.execute(sa.insert(PRESENCE_STAYS).values(
                subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
                started_ts=int(began.timestamp() * 1000) + len(key),
                ended_ts=int(end.timestamp() * 1000),
                lat=1.0, lng=2.0, radius_m=5.0, fix_count=2, build_id=build, build_lineage=whose,
                graph_id=key, unit=UNIT, identities=[PERSON], occurred_at=began,
                asserted_at=began, valid_from=began, valid_to=end))
    midnight = AT.replace(hour=0)
    listed = await scenario.service().search(
        READ, RetrievalAnchors(by_time=True), replace(BOUNDS, since=midnight, until=NOW),
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=NOW)
    assert [row.graph_id for row in listed.rows] == ["stay:lasting"]


async def test_a_plan_of_the_day_goes_before_what_else_was_told_on_it(scenario):
    for number in range(45):
        await scenario.claim(f"claim:{number}", asserted_at=AT - timedelta(minutes=number))
    await scenario.claim("claim:plan", asserted_at=BEFORE, valid_from=AT + timedelta(hours=2))
    listed = await specs(scenario, clock=lambda: AT + timedelta(days=1))["graph_search"](**DAY)
    assert ["claim", "claim:plan"] in listed["keys"]


async def test_kinds_take_turns_and_a_list_that_was_cut_says_so(scenario):
    for number in range(45):
        await scenario.claim(f"claim:{number}")
        await _deed(scenario, f"deed:{number}")
    for number in range(15):
        await scenario.exchange(f"exchange:{number}", at=AT - timedelta(hours=1))
    listed = await specs(scenario)["graph_search"](**DAY)
    # Half for what she concluded, and the other half shared by what was said and what she did.
    assert Counter(key.split(":")[0] for _, key in listed["keys"]) == {
        "claim": 20, "deed": 10, "exchange": 10}
    assert listed["status"] == "partial" and "more than is listed" in listed["note"]


async def test_a_window_of_more_than_one_read_scans_says_that_it_was_cut(scenario, monkeypatch):
    monkeypatch.setattr(query_engine_matches, "LEXICAL_SCOPE_ROWS", 2)
    await scenario.claim("claim:theirs", identities=[PERSON], asserted_at=AT - timedelta(hours=2))
    search = specs(scenario)["graph_search"]
    assert (await search(person=PERSON, **DAY))["status"] == "ok"
    for number in range(3):
        await scenario.claim(f"claim:{number}", identities=[OTHER])
    assert (await search(person=PERSON, **DAY))["status"] == "partial"


async def test_what_was_said_in_a_room_is_listed_only_where_its_people_are(scenario):
    await scenario.exchange("exchange:here")
    await scenario.exchange("exchange:other", room=OTHER_ROOM, person=OTHER)
    assert (await specs(scenario)["graph_search"](**DAY))["keys"] == [
        ["aggregate", "exchange:here"]]


async def test_rows_of_a_closed_room_take_no_place_in_a_list(scenario, monkeypatch):
    monkeypatch.setattr(query_engine_matches, "LEXICAL_SCOPE_ROWS", 2)
    await scenario.claim("claim:here", asserted_at=AT - timedelta(hours=1))
    for number in range(3):
        await scenario.claim(f"claim:{number}", origin_room=f"signal:{OTHER_ROOM}")
    listed = await specs(scenario)["graph_search"](**DAY)
    assert listed["keys"] == [["claim", "claim:here"]] and listed["status"] == "ok"


async def test_in_a_private_chat_whoever_is_in_a_room_it_reads_may_be_named(scenario):
    third = "fixture-third"
    people = scenario.persons
    scenario.persons = replace(people, by_person={
        **people.by_person, third: replace(people.by_person[OTHER], person_id=third,
                                           name="Fixture third")})
    rooms = {room.primary_id: room for room in scenario.policy.rooms()}
    rooms[OTHER_ROOM] = replace(rooms[OTHER_ROOM], persons=frozenset({OTHER, third}))
    scenario.policy = Policy(tuple(rooms.values()), _by_id={
        ("signal", key): room for key, room in rooms.items()})
    shared = {"origin_room": f"signal:{OTHER_ROOM}"}
    await scenario.claim("claim:of-third", identities=[third], **shared)
    await scenario.claim("claim:of-reader", identities=[OTHER], **shared)
    search = specs(scenario, room_id=DM, scope=None)["graph_search"]
    named = await search(person="Fixture third", **DAY)
    assert named["status"] == "ok", named
    assert named["keys"] == [["claim", "claim:of-third"]]
    # One in no room that this chat reads is as unknown as one nobody ever heard of.
    for name in ("Fixture reader", "Unknown generated person"):
        refused = await search(person=name, **DAY)
        assert refused["status"] == "nothing_found" and "No one by that name" in refused["note"]


async def test_a_private_chat_whose_people_are_unread_says_so_of_a_name(scenario, monkeypatch):
    seen = Room.scope

    async def unread(room):
        return replace(await seen(room), available=False)

    search = specs(scenario, room_id=DM, scope=None)["graph_search"]
    assert (await search(person="Unknown person", **DAY))["status"] == "nothing_found"
    monkeypatch.setattr(Room, "scope", unread)
    assert (await search(person="Unknown person", **DAY))["status"] == "unavailable"


async def test_a_name_is_unavailable_while_who_is_in_the_rooms_cannot_be_read(
    scenario, monkeypatch,
):
    async def down(*_args):
        raise AccessUnreadError

    monkeypatch.setattr(IdentityAccess, "room_refs", down)
    search = specs(scenario, room_id=DM, scope=None)["graph_search"]
    refused = await search(person="Unknown person", **DAY)
    assert (refused["status"], refused["cause"]) == ("unavailable", "access_view_unavailable")
