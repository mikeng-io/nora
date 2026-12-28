"""What was said of somebody before they joined, on real Postgres: which rows the links close, and
that a room, a private chat and the pages answer alike. B is the one who joined; A was there."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import SAME_PERSON, AcquaintanceLink
from nora.domain.lineage import ACQUAINTANCE, PORTAL, ROW, Lineage, LineageEntry, LiveRoom
from nora.domain.lineage import message as said_in
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY
from nora.memory.adapters.query_engine_search import lexical_ids
from nora.memory.app.holdings import HOLDING_BUDGET
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.wire import graph_query_engine, tell_acquaintances
from nora.persons import Persons
from nora.policy import Policy
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_graph_holdings import ago, claim, edge, intention
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, row, touch
from tests.infra.test_graph_threads import DM_B, A, B, _Graph
from tests.infra.test_retrieval_scope import ROOM, UNIT

KNOWN, IS_B, LINK = "entity:known", "entity:is-b", "claim:link"
HERE = f"signal:{ROOM}"
FROM_HERE = Lineage.of({ROW: [said_in(HERE)]}).to_json()
TELLS = Lineage.of({ROW: [said_in(HERE), LineageEntry(ACQUAINTANCE, KNOWN)]}).to_json()
CLOSED = {KNOWN, "claim:note", "claim:worry", "intention:made", "msg:said", "edit:said",
          "media:said", "exchange:said", "exchange:other", "msg:other-of-it"}
OPEN = {"claim:plan", "msg:any-other", "msg:reply", "exchange:any-other"}
BUDGET = GraphReadBudget(100, 100, 4, 100, 100, 60)


async def _entity(scenario: Any, key: str, **fields: Any) -> None:
    await scenario.graph.create(ENTITY, {
        "id": key, "unit": UNIT, "kind": "entity", "basis": "inferred", "reasoning": "told",
        "confidence": "high", "state": "admitted", "exposure": "external", "writer": "fixture",
        "asserted_at": ago(hours=2), "name": "Ben", "origin_room": HERE, "lineage": TELLS,
        **fields})


async def _exchange(scenario: Any, key: str, *members: str) -> None:
    await row(scenario, "graph_exchange", key, platform="signal", conversation_id=ROOM,
              first_ts=1, first_id=1, last_ts=2, last_id=2, text="Unknown: he is divorced",
              members=list(members), lineage=FROM_HERE)
    for member in members:
        await edge(scenario, key, member, "cites")


@pytest.fixture
async def world(scenario: Any) -> Any:
    """A told of B in the room before B was there: one note, one that worries about him, a promise
    made from it, a plan he is part of, and what was said."""
    native = await message(scenario, "msg:said", "he is divorced")
    await message(scenario, "msg:reply", "poor man")
    await message(scenario, "msg:any-other", "somebody divorced, I forgot who")
    await message(scenario, "msg:other-of-it", "a walk in the rain")
    await touch(scenario, "message_edit", "edit:said", native, body="he is newly divorced")
    await media(scenario, "media:said", native)
    await _exchange(scenario, "exchange:said", "msg:said", "msg:reply")
    await _exchange(scenario, "exchange:other", "msg:other-of-it")
    await _exchange(scenario, "exchange:any-other", "msg:any-other")
    await _entity(scenario, KNOWN)
    await claim(scenario, "claim:note", lineage=TELLS)
    await claim(scenario, "claim:worry", lineage=TELLS, state="live")
    await claim(scenario, "claim:plan", lineage=FROM_HERE, sort="plan")
    await intention(scenario, "intention:made", lineage=TELLS)
    for source, target in (("claim:note", "msg:said"), ("claim:plan", "msg:said"),
                           ("claim:worry", "exchange:other"), (KNOWN, "msg:said")):
        await edge(scenario, source, target, "cites")
    for note in ("claim:note", "claim:plan"):
        await edge(scenario, note, KNOWN, "about")
    return scenario


async def _link(scenario: Any, key: str = LINK, *, to: str = IS_B, **fields: Any) -> None:
    if to == IS_B:
        await _entity(scenario, IS_B, basis="computed", reasoning=None, confidence=None, name=B,
                      pointer_kind="identity", pointer_ref=B, origin_room=None, lineage={})
    await claim(scenario, key, **{"part": "fact", "attribute": SAME_PERSON, "value": "Ben",
                                  "lineage": TELLS, **fields})
    for end in (KNOWN, to):
        await edge(scenario, key, end, "about")


def _access(scenario: Any) -> IdentityAccess:
    access = managed_member_access(scenario.persons)[1]
    tell_acquaintances(scenario.engine, access)
    return access


async def _links(scenario: Any) -> tuple[AcquaintanceLink, ...]:
    return await _access(scenario).acquaintance_links(UNIT)


async def _on_pages(scenario: Any, viewer: str, ids: set[str]) -> set[str]:
    async with _Graph(scenario, _access(scenario)).engine.open_member(
            UNIT, viewer, GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
        opened = await read.open_rows(tuple(sorted(ids)), projection="structure")
    assert opened.status == "ok"
    return {found.graph_id for found in opened.values}


def _engine(scenario: Any) -> Any:
    policy = Policy(tuple(r for r in scenario.policy.rooms() if r.primary_id == ROOM),
                    _primary=UNIT)
    access = IdentityAccess.for_files(scenario.persons, policy)
    tell_acquaintances(scenario.engine, access)
    return graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(policy, access=access))


async def _told(scenario: Any, place: ReadingRoom, ids: set[str], words: str = "") -> set[str]:
    async with _engine(scenario).open_audience(
            place, frozenset(), GraphReadTime(datetime.now(UTC)), BUDGET) as read:
        found = await (read.lexical(words) if words else
                       read.open_rows(tuple(sorted(ids)), projection="structure"))
    assert found.status == "ok", found
    return {one.graph_id for one in found.values}


THE_ROOM = ReadingRoom("signal", ROOM, LiveRoom(frozenset({A, B})))
HIS_CHAT, HER_CHAT = ReadingRoom(PORTAL, B), ReadingRoom(PORTAL, A)


async def test_what_was_said_before_he_joined_is_closed_to_him_everywhere(world) -> None:
    everything = CLOSED | OPEN
    places = (THE_ROOM, HIS_CHAT, HER_CHAT)
    for place in places:
        assert await _told(world, place, everything) == everything, "nothing before the link"
    await _link(world)
    for place, shown in zip(places, (OPEN, OPEN, everything), strict=True):
        assert await _told(world, place, everything) == shown, place
    # The pages show an entity to nobody, and what they show of the rest is the same.
    assert await _on_pages(world, B, everything) == OPEN
    assert await _on_pages(world, A, everything) >= everything - {KNOWN}


async def test_a_search_leaves_it_out_before_it_picks_its_results(world) -> None:
    """Words are searched in the stored exchanges, which hold the messages word for word."""
    await _link(world)
    assert await _told(world, HER_CHAT, set(), "divorced") == {
        "exchange:said", "exchange:other", "exchange:any-other"}
    for place in (THE_ROOM, HIS_CHAT):
        now = GraphReadTime(datetime.now(UTC))
        async with _engine(world).open_audience(place, frozenset(), now, BUDGET) as read:
            picked = await lexical_ids(read._conn, UNIT, now, read._audience.scope, "divorced")
        assert picked.ids == ("exchange:any-other",), "nothing is left for the guard to take out"
        assert await _told(world, place, set(), "divorced") == {"exchange:any-other"}, place


async def test_the_link_itself_is_closed_to_him(world) -> None:
    await _link(world)
    for place, shown in ((THE_ROOM, set()), (HIS_CHAT, set()), (HER_CHAT, {LINK})):
        assert await _told(world, place, {LINK}) == shown


@pytest.mark.parametrize("fields", [
    {"confidence": "low"}, {"state": "retired"}, {"state": "superseded"},
    {"valid_to": ago(minutes=1)}, {"attribute": "role"},
], ids=["she only wonders", "taken back", "replaced", "ended", "another fact"])
async def test_what_she_does_not_hold_likely_now_closes_nothing(world, fields) -> None:
    await _link(world, **fields)
    assert await _links(world) == ()
    assert await _told(world, THE_ROOM, CLOSED) == CLOSED


async def test_a_wrong_link_that_is_taken_back_leaves_nothing_closed(world) -> None:
    await _link(world)
    assert not await _told(world, THE_ROOM, CLOSED)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == LINK).values(state="retired"))
    assert await _told(world, THE_ROOM, CLOSED) == CLOSED


async def test_a_note_that_was_replaced_still_closes_what_it_cites(world) -> None:
    await _link(world)
    async with world.engine.begin() as conn:
        await conn.execute(
            sa.update(CLAIM).where(CLAIM.c.id == "claim:note").values(state="superseded"))
        await conn.execute(sa.update(EDGE).where(EDGE.c.src_id == KNOWN).values(state="retired"))
    link, = await _links(world)
    assert "msg:said" in link.records


async def test_an_account_nobody_registered_is_read_until_somebody_registers_it(world) -> None:
    await _entity(world, "entity:account", source_ref_kind="account",
                  source_ref_value="signal:the-new-account", lineage=FROM_HERE)
    await _link(world, to="entity:account")
    link, = await _links(world)
    assert not link.persons and link.accounts == {("signal", "the-new-account")}
    assert "the-new-account" not in repr(link)
    world.persons = Persons(dict(world.persons.by_person),
                            {("signal", DM_B): B, ("signal", "the-new-account"): B})
    link, = await _links(world)
    assert link.persons == {B} and not link.accounts


async def test_a_link_with_one_end_and_one_of_another_unit_say_nothing(world) -> None:
    await claim(world, LINK, part="fact", attribute=SAME_PERSON, value="Ben", lineage=TELLS)
    await edge(world, LINK, KNOWN, "about")
    assert await _links(world) == ()
    await _link(world, "claim:whole")
    assert len(await _links(world)) == 1
    assert await _access(world).acquaintance_links("another-unit") == ()


async def test_links_that_cannot_be_read_make_the_answer_partial_and_never_nothing(world) -> None:
    engine = _engine(world)

    async def down(_: str) -> tuple[AcquaintanceLink, ...]:
        raise OSError("down")

    engine._access.access.acquaintance_links = down
    async with engine.open_audience(
            THE_ROOM, frozenset(), GraphReadTime(datetime.now(UTC)), BUDGET) as read:
        told = await read.open_rows(("claim:plan",), projection="structure")
        kept = await read.open_rows(("claim:note", "claim:plan"), projection="structure")
    assert told.status == "ok" and kept.status == "partial"
    assert kept.stop is not None and kept.stop.bound == "acquaintances"
    assert [found.graph_id for found in kept.values] == ["claim:plan"]
