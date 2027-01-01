"""What was said of somebody before they joined, on real Postgres: which rows the links close, and
that a room, a private chat and the pages answer alike. B is the one who joined; A was there."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import SAME_PERSON, AcquaintanceLink
from nora.domain.api import ReadOutcome
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ACQUAINTANCE, PORTAL, ROW, Lineage, LineageEntry, LiveRoom
from nora.domain.lineage import message as said_in
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.adapters.query_engine_search import lexical_ids
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.app.holdings import HOLDING_BUDGET, HoldingReads
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.query_engine import LINKS_UNREAD, GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import (
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
)
from nora.memory.wire import graph_query_engine, tell_acquaintances
from nora.persons import Persons
from nora.policy import Policy
from tests.infra.managed_member_access import claims_page, managed_member_access
from tests.infra.test_graph_holdings import ago, claim, edge, intention
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import media, message, row, touch
from tests.infra.test_graph_threads import DM_B, A, B, _Bindings, _Graph, _label, _screen
from tests.infra.test_retrieval_scope import ROOM, UNIT

KNOWN, IS_B, LINK = "entity:known", "entity:is-b", "claim:link"
HERE = f"signal:{ROOM}"
FROM_HERE = Lineage.of({ROW: [said_in(HERE)]}).to_json()
TELLS = Lineage.of({ROW: [said_in(HERE), LineageEntry(ACQUAINTANCE, KNOWN)]}).to_json()
CLOSED = {KNOWN, "claim:note", "claim:worry", "intention:made", "msg:said", "edit:said",
          "media:said", "exchange:said", "exchange:other", "msg:other-of-it"}
OPEN = {"claim:plan", "msg:any-other", "msg:reply", "exchange:any-other"}
BUDGET = GraphReadBudget(100, 100, 100, 100, 60)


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
    access = managed_member_access(scenario.persons, policy=scenario.policy)[1]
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


async def test_a_row_nobody_could_look_at_is_left_out_and_said_to_be(world) -> None:
    engine = _engine(world)

    async def down(_: str) -> tuple[AcquaintanceLink, ...]:
        raise OSError("down")

    engine._access.access.acquaintance_links = down
    async with engine.open_audience(
            THE_ROOM, frozenset(), GraphReadTime(datetime.now(UTC)), BUDGET) as read:
        told = await read.open_rows(("claim:plan",), projection="structure")
        kept = await read.open_rows(("claim:note", "claim:plan"), projection="structure")
        said = await read.open_rows(("msg:any-other",), projection="structure")
        again = await read.open_rows(("claim:plan",), projection="structure")
        fit = replace(BUDGET, anchors=1)
    async with engine.open_audience(
            THE_ROOM, frozenset(), GraphReadTime(datetime.now(UTC)), fit) as read:
        full = await read.open_rows(("claim:note", "claim:plan"), projection="structure")
    assert full.reasons == ("open_anchors", LINKS_UNREAD) and full.rows_withheld
    assert told.status == again.status == "ok", "another read of the same session is whole"
    for found, shown in ((kept, ["claim:plan"]), (said, [])):
        assert found.rows_withheld and found.cause == LINKS_UNREAD
        assert [row.graph_id for row in found.values] == shown


async def _down(_: str) -> tuple[AcquaintanceLink, ...]:
    raise OSError("down")


async def test_a_search_that_could_not_look_says_so(world) -> None:
    """It finds what is open, and never says that there is nothing."""
    engine = _engine(world)
    engine._access.access.acquaintance_links = _down
    service = RetrievalService(SqlRetrieval(
        world.engine, engine._access.access, engine._access._lineage, None), None)
    now = datetime.now(UTC)
    bounds = RetrievalBounds(1, 8, 20, ago(days=7), now)
    for asked in (RetrievalAnchors(query="divorced"), RetrievalAnchors(exact_terms=("divorced",)),
                  RetrievalAnchors(kind="message", exact_terms=("divorced",))):
        found = await service.search(THE_ROOM, asked, bounds, concerns=frozenset(), as_of=None,
                                     already_shown=frozenset(), now=now)
        assert (found.status, found.cause, found.rows) == ("partial", LINKS_UNREAD, ()), asked
        assert found.coverage != "complete" and found.match_count is None
    # Also where only what is walked to was left out.
    for ids in (("claim:plan", "claim:note"), ("claim:plan",), ("claim:note",)):
        walked = await service.retrieve(
            THE_ROOM, RetrievalAnchors(graph_ids=ids), bounds, now=now)
        # Nor does it know then how many lines came since what it shows.
        causes = ("items_since_unavailable", LINKS_UNREAD)["claim:plan" not in ids:]
        assert (walked.status, walked.cause) == ("partial", ", ".join(causes))
        assert {found.graph_id for found in walked.rows} == {"claim:plan"} & set(ids)


async def test_a_page_that_could_not_look_shows_the_rest_and_says_so(world) -> None:
    access = _access(world)
    access.acquaintance_links = _down
    async with _Graph(world, access).engine.open_member(
            UNIT, B, GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
        page = await read.open_holdings(None, 50)
    assert page.rows_withheld and page.cause == LINKS_UNREAD
    assert "claim:plan" in {found.graph_id for found in page.values}
    assert not CLOSED & {found.graph_id for found in page.values}
    graph = _Graph(world, access)
    reads = HoldingReads(graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,
                         screen=_screen(), room_label=_label)
    alone = await reads.get_holding(B, holding_id="claim:note")
    assert alone.outcome is ReadOutcome.UNAVAILABLE, "which is not that there is none"
    both = await reads.list_words(B, unit=UNIT, ids=("claim:note", "claim:plan"))
    assert both.payload is not None and not both.payload.complete
    assert [shown.id for shown in both.payload.items] == ["claim:plan"]


async def _on_the_claims_page(scenario: Any, viewer: str, access: IdentityAccess) -> dict[str, Any]:
    claims = claims_page(scenario, UNIT, access)
    return {told["id"]: told["evidence"] for told in await claims.read(
        unit=UNIT, viewer=viewer, viewer_rooms={("signal", ROOM)})}


async def test_the_claims_about_him_are_closed_to_him_and_so_is_what_they_cite(world) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).values(identities=[A, B]))
    access = _access(world)
    for viewer in (A, B):
        told = await _on_the_claims_page(world, viewer, access)
        assert {"claim:note", "claim:worry", "claim:plan"} <= set(told)
        assert [cited["text"] for cited in told["claim:plan"]] == ["he is newly divorced"]
    await _link(world)
    assert await _on_the_claims_page(world, B, access) == {"claim:plan": []}
    assert await _on_the_claims_page(world, A, access) == told
    access.acquaintance_links = _down
    with pytest.raises(RetrievalUnavailableError):
        await _on_the_claims_page(world, B, access)
    access.acquaintance_links = None
    with pytest.raises(RetrievalUnavailableError):
        await _on_the_claims_page(world, B, access)
    # Where no claim tells of anybody, a message that one cites may still be closed.
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id != "claim:plan").values(
            identities=[A]))
    assert set(await _on_the_claims_page(world, B, access)) == {"claim:plan"}
    access.acquaintance_links = _down
    with pytest.raises(RetrievalUnavailableError):
        await _on_the_claims_page(world, B, access)


async def test_a_link_that_was_revoked_closes_nothing(world) -> None:
    await _link(world)
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_claim_revocation (unit, graph_id) VALUES (:unit, :link)"),
            {"unit": UNIT, "link": LINK})
    assert await _links(world) == ()


async def test_what_a_promise_rests_on_is_closed_like_what_a_note_cites(world) -> None:
    await edge(world, "intention:made", "exchange:any-other", "rests_on")
    await _link(world)
    assert await _told(world, THE_ROOM, {"exchange:any-other", "msg:any-other"}) == set()


async def test_a_pass_that_could_not_look_who_somebody_is_says_so_at_once(world) -> None:
    engine = _engine(world)
    anchors = SqlPassAnchors(world.engine, engine._access.access, engine._access._lineage)
    now = datetime.now(UTC)
    changed = GraphStimulus(
        UNIT, "new_item", "claim:plan", now, "claim", dependents=("claim:note",))
    seeds = partial(anchors.build, declaration("wake"), WakeInput((changed,)),
                    PassScope(THE_ROOM, UNIT), now)
    assert (await seeds()).partial == ()
    engine._access.access.acquaintance_links = _down
    unsure = await seeds()
    assert unsure.cause is None and unsure.partial == (LINKS_UNREAD,)


async def test_what_lies_behind_a_version_kept_back_is_not_looked_up(world) -> None:
    kept_back = Lineage.of({ROW: [said_in("signal:elsewhere")]}).to_json()
    await claim(world, "claim:v0", state="superseded")
    await claim(world, "claim:v1", state="superseded", replaces="claim:v0", lineage=kept_back)
    await claim(world, "claim:v2", replaces="claim:v1", lineage=TELLS)
    engine = _engine(world)
    engine._access.access.acquaintance_links = _down
    async with engine.open_audience(
            THE_ROOM, frozenset(), GraphReadTime(datetime.now(UTC)), BUDGET) as read:
        assert (await read.resolve_rows(("claim:v0",))).values == ()
        assert read.left_out is None
