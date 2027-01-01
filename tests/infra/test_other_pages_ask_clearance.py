"""The one table of cases of `test_own_pages_ask_clearance`, asked of threads, holdings, posts and
change notices: the same people and records, and the answer of somebody's private chat with Nora.
Anna, Ben and Carl are in Friends, where location is on; only Anna and Ben are in Games."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import timedelta
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.api import ContractName
from nora.domain.changes import Change
from nora.domain.lineage import PORTAL, LineageEntry, LiveRoom, message
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    INTENTION,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.schema import MESSAGES
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.app.holding_notices import HoldingChangeAudience
from nora.memory.app.member_posts import MemberPosts, posts_view
from nora.memory.domain.holdings import Window
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from tests.infra.managed_member_access import Circles
from tests.infra.test_own_pages_ask_clearance import (
    ALL,
    ANNA,
    BEN,
    CARL,
    CASES,
    CHAT,
    FRIENDS,
    GAMES,
    PEOPLE,
    THOSE_OF_GAMES,
    F,
    G,
    World,
    _keep,
    _on,
)
from tests.infra.test_own_pages_ask_clearance import world as world
from tests.infra.test_retrieval_scope import AT, UNIT, write_edge
from tests.infra.test_situation_staleness import intention

LATER = GraphReadTime(AT + timedelta(days=1))
BUDGET = GraphReadBudget(
    anchors=200, candidates=200, edges=200, rows=200, seconds=30)
SPAN = Window(AT - timedelta(days=30), AT + timedelta(days=30))

#: By the item's id: how it is written, and who may know it.
ITEMS: dict[str, tuple[dict[str, Any], frozenset[str]]] = {
    "line-of-friends": ({"room": FRIENDS, "origin_room": F}, ALL),
    "line-of-games": ({"room": GAMES, "origin_room": G}, THOSE_OF_GAMES),
    "line-of-annas-chat": (
        {"room": ANNA, "origin_room": CHAT, "platform": PORTAL, "dm": True}, frozenset({ANNA})),
    "line-that-rests-on-games": (
        {"room": FRIENDS, "origin_room": F, "lineage": _on(message(F), message(G))},
        THOSE_OF_GAMES),
    "line-with-where-ben-is": (
        {"room": FRIENDS, "origin_room": F, "exposure": "location",
         "lineage": _on(message(F), LineageEntry("presence", BEN))}, ALL),
    "line-with-where-carl-is": (
        {"room": FRIENDS, "origin_room": F, "exposure": "location",
         "lineage": _on(message(F), LineageEntry("presence", CARL))}, frozenset({CARL})),
    "line-of-no-room": ({"room": FRIENDS, "origin_room": None}, frozenset()),
    "post": ({"poster": BEN}, ALL),
}


def _engine(world: World) -> Any:
    policy = world.scenario.policy

    async def viewer(who: str) -> ViewerScopes:
        rooms = {("signal", room.primary_id): UNIT for room in policy.rooms()
                 if who in (room.persons or ())}
        return ViewerScopes(units=frozenset({UNIT}), rooms=frozenset(rooms),
                            direct_units=frozenset({UNIT}), room_units=MappingProxyType(rooms))

    engine = graph_query_engine(
        world.scenario.engine, world.access,
        LineagePolicy.from_policy(policy, access=world.access), viewer_access=viewer)
    engine.viewer = viewer
    return engine


@asynccontextmanager
async def _page(world: World, who: str, budget: GraphReadBudget = BUDGET) -> AsyncIterator[Any]:
    async with _engine(world).open_member(UNIT, who, LATER, budget) as read:
        yield read


async def _chat(world: World, who: str, ids: Iterable[str]) -> set[str]:
    """Which of `ids` may be read in somebody's private chat with Nora."""
    reading = ReadingRoom(PORTAL, who, LiveRoom(frozenset({who})))
    async with _engine(world).open_audience(reading, frozenset(), LATER, BUDGET) as read:
        opened = await read.open_rows(tuple(ids))
    assert opened.status == "ok", opened
    return {row.graph_id for row in opened.values}


async def _held(world: World, who: str) -> set[str]:
    """What the holdings page has beside the open intentions, which `_open` answers."""
    async with _page(world, who) as read:
        found = await read.holdings(SPAN, None, 150)
    assert found.status == "ok", found
    return {row.graph_id for row in found.values if row.kind != "intention"}


async def _open(world: World, who: str) -> set[str]:
    async with _page(world, who) as read:
        found = await read.anchor_candidates()
        by_id = await read.open_holdings(None, 150)
    assert found.status == by_id.status == "ok"
    threads = {row.graph_id for row in found.values}
    assert threads == {row.graph_id for row in by_id.values if row.kind == "intention"}
    return threads


async def _told(world: World, who: str, table: sa.Table) -> set[str]:
    """Whose change, published as the database does it, `who` is told of."""
    part = table.c.part if table is CLAIM else sa.null()
    async with world.scenario.engine.connect() as conn:
        keys = (await conn.execute(sa.select(table.c.id, sa.func.jsonb_build_array(
            sa.func.nora_graph_notice_image(
                table.name, part, table.c.exposure, table.c.origin_room, table.c.identities,
                table.c.lineage))))).all()
    view = await _audience(world).reach(who)
    assert view is not None
    return {key for key, image in keys if view.sees(
        Change(ContractName.GRAPH, ("holdings", "threads"), (UNIT, json.dumps(image))))}


def _audience(world: World) -> HoldingChangeAudience:
    engine = _engine(world)
    return HoldingChangeAudience(engine, engine.viewer, clock=lambda: LATER.clock)


async def _intend(world: World, cases: dict[str, Any] | None = None) -> None:
    for key, (planes, _) in (cases or CASES).items():
        await intention(world.scenario, f"to-do:{key}", **{
            "identities": list(PEOPLE), "exposure": "external", "owed_to": ANNA,
            "content": f"kept {key}", **planes})


async def _items(world: World) -> None:
    for key, (planes, _) in ITEMS.items():
        if (poster := planes.get("poster")) is not None:
            await world.scenario.social(key, poster)
        else:
            await world.scenario.item(key, f"words of {key}", person=ANNA, **{
                "exposure": "external", **planes})


def _of(cases: dict[str, tuple[Any, Iterable[str]]], who: str) -> set[str]:
    return {key for key, (_, open_to) in cases.items() if who in open_to}


@pytest.mark.beside_closed_rows(
    "query_engine_holdings.window_rows",
    "query_engine_matches.exact_matches",
)
async def test_holdings_and_a_change_of_them_follow_the_private_chat(world) -> None:
    await _keep(world)
    for who in PEOPLE:
        shown = await _held(world, who)
        assert shown == _of(CASES, who), who
        assert shown == await _chat(world, who, CASES) == await world.chat(who), who
        assert shown == await _told(world, who, CLAIM), who


@pytest.mark.beside_closed_rows("query_engine_holdings.open_rows_range")
async def test_threads_and_a_change_of_them_follow_the_private_chat(world) -> None:
    await _intend(world)
    for who in PEOPLE:
        shown = await _open(world, who)
        assert shown == {f"to-do:{key}" for key in _of(CASES, who)}, who
        assert shown == await _chat(world, who, [f"to-do:{key}" for key in CASES]), who
        assert shown == await _told(world, who, INTENTION), who


async def test_what_was_said_and_posted_follows_the_private_chat(world) -> None:
    await _items(world)
    for who in PEOPLE:
        shown = await _held(world, who)
        assert shown == _of(ITEMS, who), who
        assert shown == await _chat(world, who, ITEMS), who


async def test_who_leaves_or_joins_a_room_has_what_the_chat_has_and_hears_of_it(world) -> None:
    await _keep(world)
    await _intend(world)
    was = await _audience(world).reach(CARL)
    world.move({FRIENDS: (ANNA, BEN), GAMES: PEOPLE})
    shown, now = await _held(world, CARL), await _audience(world).reach(CARL)
    assert "said-in-games" in shown
    assert not {"said-in-friends", "from-both", "where-ben-was", "told-of-him"} & shown
    assert shown == await world.chat(CARL) == await _told(world, CARL, CLAIM)
    assert {f"to-do:{key}" for key in shown} == await _open(world, CARL)
    assert now.lost_since(was) and now.gained_since(was)
    world.move({FRIENDS: PEOPLE, GAMES: PEOPLE})
    shown, both = await _held(world, CARL), await _audience(world).reach(CARL)
    assert {"said-in-games", "said-in-friends", "from-both", "where-ben-was"} <= shown
    assert "told-of-him" not in shown
    assert shown == await world.chat(CARL) == await _told(world, CARL, CLAIM)
    assert both.gained_since(now) and not both.lost_since(now)


async def test_somebody_in_no_room_has_their_private_chat_alone(world) -> None:
    await _keep(world)
    await _items(world)
    world.move({FRIENDS: (BEN, CARL), GAMES: (BEN,)})
    assert await _held(world, ANNA) == {"said-in-annas-chat", "line-of-annas-chat"}
    world.access._authority.without_direct.add(ANNA)
    assert await _held(world, ANNA) == set()
    assert await _open(world, ANNA) == set()


async def test_a_deed_and_a_link_are_asked_about_themselves(world) -> None:
    """A link that rests on Games carries nothing to Carl, though he may see both its ends."""
    await world.scenario.claim("top", part="situation", exposure="external", origin_room=F)
    for key, origin in (("by-friends", F), ("by-games", G)):
        await world.scenario.claim(key, part="situation", exposure="external", origin_room=F)
        await write_edge(world.scenario, "top", key, "rests_on", exposure="external",
                         origin_room=origin)
    for who, seen in ((ANNA, {"by-friends", "by-games"}), (CARL, {"by-friends"})):
        async with _page(world, who) as read:
            lines = await read.holding_lines(("top",))
            edges, _ = await read.edge_batch(("top",), ("rests_on",))
        assert {line.target for line in lines.values} == seen, who
        assert {row.edge.target for row in edges.values} == seen, who


@pytest.mark.beside_closed_rows("query_engine_sightings.sighted_people")
async def test_who_is_in_a_post_is_told_by_a_link_that_may_be_known(world) -> None:
    await world.scenario.social("post", BEN)
    for name, origin in ((BEN, None), (ANNA, G)):
        await world.scenario.claim(
            f"seen:{name}", part="sighting", exposure="external", identities=[name],
            origin_room=None, lineage=_on(LineageEntry("social", BEN)))
        await write_edge(world.scenario, f"seen:{name}", "post", "cites", origin_room=origin)
    for who, seen in ((ANNA, (ANNA, BEN)), (CARL, (BEN,))):
        async with _page(world, who) as read:
            found = await read.sighted(("post",))
        assert (found.status, dict(found.values)) == ("ok", {"post": tuple(sorted(seen))}), who


async def _pictured(world: World, key: str, said: str, talk: str, origin: str) -> None:
    """A picture that came with the message `said`, which `talk` cites by a link from `origin`."""
    async with world.scenario.engine.begin() as conn:
        await conn.execute(sa.update(EDGE).where(
            EDGE.c.src_id == talk, EDGE.c.dst_id == said).values(origin_room=origin))
        await conn.execute(sa.insert(REGISTRY).values(
            id=f"picture-{key}", unit=UNIT, kind="item", table_name="media_item"))
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            graph_id=f"picture-{key}", unit=UNIT, kind="item", basis="observed", state="live",
            writer="fixture", exposure="external", origin_room=F, identities=[ANNA],
            occurred_at=AT, asserted_at=AT, sha256=f"{key:0<64}".replace("-", "0"),
            media_type="image/png", message_id=sa.select(MESSAGES.c.id).where(
                MESSAGES.c.graph_id == said).scalar_subquery()))


async def test_a_conversation_has_no_picture_by_a_link_that_is_closed(world) -> None:
    for key, origin in (("talk-of-friends", F), ("talk-by-games", G)):
        said = await world.scenario.exchange(
            key, "look", room=FRIENDS, person=ANNA, exposure="external")
        await _pictured(world, key, said, key, origin)
    talks = ("talk-of-friends", "talk-by-games")
    for who, seen in ((ANNA, set(talks)), (CARL, {"talk-of-friends"})):
        async with _page(world, who) as read:
            found = await read.newest_media(talks, 3)
        assert (found.status, {asked for asked, _, _ in found.values}) == ("ok", seen), who


@pytest.mark.beside_closed_rows("query_engine_member.newest_media")
async def test_a_picture_by_a_closed_link_takes_no_place_of_one_that_may_be_shown(world) -> None:
    older = await world.scenario.exchange(
        "talk", "look", room=FRIENDS, person=ANNA, exposure="external")
    await _pictured(world, "older", older, "talk", F)
    await world.scenario.item(
        "newer", "and this", room=FRIENDS, person=ANNA, exposure="external",
        at=AT + timedelta(minutes=5))
    await write_edge(world.scenario, "talk", "newer", "cites", writer="SqlExchanges")
    await _pictured(world, "newer", "newer", "talk", G)
    for who, first in ((ANNA, "picture-newer"), (CARL, "picture-older")):
        async with _page(world, who) as read:
            found = await read.newest_media(("talk",), 1)
        assert (found.status, [one.graph_id for _, _, one in found.values]) == ("ok", [first]), who


@pytest.mark.beside_closed_rows("query_engine_member.anchor_candidates")
async def test_hidden_rows_take_no_place_of_those_that_may_be_shown(world) -> None:
    hidden = {f"hidden-{n:02}": ({"origin_room": G}, set()) for n in range(30)}
    await _keep(world, hidden)
    await _intend(world, hidden)
    await _keep(world, {"open": ({"origin_room": F}, ALL)})
    await _intend(world, {"open": (
        {"origin_room": F, "asserted_at": AT - timedelta(days=2)}, ALL)})
    few = GraphReadBudget(anchors=200, candidates=5, edges=5, rows=5, seconds=30)
    async with _page(world, CARL, few) as read:
        page = await read.holdings(SPAN, None, 1)
        threads = await read.anchor_candidates()
    assert (page.status, [row.graph_id for row in page.values]) == (
        "ok", ["open", "to-do:open"])
    assert (threads.status, [row.graph_id for row in threads.values]) == ("ok", ["to-do:open"])


@pytest.mark.parametrize("fails", ["down", "direct_down"])
async def test_somebody_whose_rooms_cannot_be_read_gets_no_page_and_no_notice(
    world, fails,
) -> None:
    await _keep(world)
    await world.scenario.social("post", BEN)
    setattr(world.access._authority, fails, True)
    with pytest.raises(RetrievalUnavailableError):
        async with _page(world, CARL):
            pytest.fail("a page opened for somebody whose rooms nobody could read")
    assert await _audience(world).reach(CARL) is None
    with pytest.raises(RetrievalUnavailableError):
        await _posts(world).read(CARL, UNIT, _loaded, lambda ids: dict.fromkeys(ids, BEN))


@pytest.mark.parametrize("direct", [True, False])
async def test_unread_circles_say_nothing_of_what_is_closed_whoever_shares(world, direct) -> None:
    """Where Ben was is told with something said in Games: to Carl that is closed whoever shares
    where they are, and to Ben it is his own, so their pages are whole; for Anna nobody could
    look."""
    told = _on(message(G), LineageEntry("presence", BEN))
    cases = {"said-in-friends": CASES["said-in-friends"], "told-in-games": (
        {"origin_room": None, "exposure": "location", "lineage": told}, THOSE_OF_GAMES)}
    await _keep(world, cases)
    await _intend(world, cases)
    if not direct:
        world.access._authority.without_direct.update(PEOPLE)
    world.access._presence_accounts = Circles(None)
    for who, status, more in ((CARL, "ok", []), (BEN, "ok", ["told-in-games"]),
                              (ANNA, "unavailable", [])):
        async with _page(world, who) as read:
            held = await read.holdings(SPAN, None, 150)
            threads = await read.anchor_candidates()
            asked = await read.open_rows(tuple(cases))
        claims = {"said-in-friends", *more}
        plans = {f"to-do:{key}" for key in claims}
        for found, seen in ((held, claims | plans), (threads, plans), (asked, claims)):
            lacks = "partial" if status == "unavailable" and found is held else status
            assert (found.status, {row.graph_id for row in found.values}) == (lacks, seen), who
        assert await _told(world, who, CLAIM) == claims


async def test_what_is_told_of_an_acquaintance_is_unavailable_only_where_it_may_be_theirs(
    world,
) -> None:
    told = CASES["told-of-him"][0]["lineage"]
    world.access.acquaintance_links = None
    await _keep(world, {"said-in-friends": CASES["said-in-friends"],
                        "told-in-games": ({"origin_room": G, "lineage": told}, set())})
    assert await _held(world, CARL) == {"said-in-friends"}
    await _keep(world, {"told-of-him": CASES["told-of-him"]})
    async with _page(world, CARL) as read:
        assert (await read.holdings(SPAN, None, 150)).status == "partial"


async def test_a_record_that_a_link_names_is_closed_by_its_id(world) -> None:
    async def links(_: str) -> tuple[AcquaintanceLink, ...]:
        return (AcquaintanceLink(
            "entity:known-as-carl", frozenset({CARL}), records=frozenset({"line-of-friends"})),)

    world.access.acquaintance_links = links
    await _items(world)
    assert "line-of-friends" not in await _held(world, CARL)
    assert "line-of-friends" in await _held(world, ANNA)


async def test_what_may_be_viewed_is_asked_before_who_is_in_the_rooms(world) -> None:
    """Whoever compares it after a read then learns of somebody who left in between."""
    asked, engine = [], _engine(world)
    ask, view = world.access._authority.check_many, engine._viewer_access

    async def rooms(questions: Any) -> Any:
        asked.append("rooms")
        return await ask(questions)

    async def viewer(who: str) -> Any:
        asked.append("viewer")
        return await view(who)

    world.access._authority.check_many, engine._viewer_access = rooms, viewer
    async with engine.open_member(UNIT, ANNA, LATER, BUDGET):
        assert asked[0] == "viewer" and "rooms" in asked


async def test_a_page_asks_who_may_see_it_once_however_many_rows_it_holds(world) -> None:
    asked = 0
    ask = world.access._authority.check_many

    async def counted(questions: Any) -> Any:
        nonlocal asked
        asked += 1
        return await ask(questions)

    world.access._authority.check_many = counted
    costs = []
    for more in (2, 40):
        await _keep(world, {f"row-{more}-{n}": ({"origin_room": F}, ALL) for n in range(more)})
        await _intend(world, {f"row-{more}-{n}": ({"origin_room": F}, ALL) for n in range(more)})
        asked = 0
        async with _page(world, CARL) as read:
            before = asked
            assert (await read.holdings(SPAN, None, 150)).status == "ok"
            assert (await read.anchor_candidates()).status == "ok"
        assert asked == before, "a row asked who may see it"
        costs.append(asked)
    assert costs[0] == costs[1]


async def _loaded() -> tuple[str, ...]:
    return ("post",)


def _posts(world: World) -> MemberPosts:
    engine = _engine(world)
    return MemberPosts(graph=engine, viewer_access=engine.viewer, bindings=world.bindings,
                       screen=lambda text: None, standings=None, clock=lambda: LATER.clock)


async def test_a_post_and_a_change_of_one_are_for_those_of_the_units_rooms(world) -> None:
    await world.scenario.social("post", BEN)

    async def seen(who: str) -> tuple[set[str], bool]:
        read = await _posts(world).read(who, UNIT, _loaded, lambda ids: dict.fromkeys(ids, BEN))
        view = posts_view(await _audience(world).reach(who))
        return set(read.posts) if read is not None else set(), UNIT in view.units

    assert [await seen(who) for who in PEOPLE] == [({"post"}, True)] * 3
    world.move({FRIENDS: (ANNA, BEN), GAMES: (ANNA, BEN)})
    assert await seen(CARL) == (set(), False) and await seen(ANNA) == ({"post"}, True)
    await world.access._bindings.set_social((BEN,), reading=False, set_by=BEN)
    assert (await seen(ANNA))[0] == set(), "Ben lets none be read"
    await _keep(world, {"a-post-of-bens": CASES["a-post-of-bens"]})
    assert await _held(world, ANNA) == set() == await _told(world, ANNA, CLAIM)
