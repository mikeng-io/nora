"""One table of cases on real Postgres, asked of the search in somebody's private chat with Nora
and of the You page: the same people and the same records, and one answer. Anna, Ben and Carl are
in Friends, where location is on; only Anna and Ben are in Games (docs/design/principles.md)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, replace
from typing import Any
from uuid import uuid4

import pytest

from nora.access import IdentityAccess
from nora.domain.access_contract import Action
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.identity import Identifier
from nora.domain.lineage import PORTAL, ROW, Lineage, LineageEntry, LiveRoom, message
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.domain.resource_registry import unit_address
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.memory.domain.retrieval import (
    ReadingRoom,
    RetrievalAnchors,
    RetrievalUnavailableError,
)
from nora.people.app.managed import ManagedServices
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from tests.infra.managed_member_access import Circles, claims_page, managed_member_access
from tests.infra.test_retrieval_scope import AT, BOUNDS, UNIT, Scenario, write_edge
from tests.unit.test_portal_room import allow

ANNA, BEN, CARL = PEOPLE = "fixture-anna", "fixture-ben", "fixture-carl"
FRIENDS, GAMES = "fixture-friends", "fixture-games"
F, G, CHAT = f"signal:{FRIENDS}", f"signal:{GAMES}", f"{PORTAL}:{ANNA}"
BEFORE_CARL = "entity:known-as-carl"
#: Somebody Nora knew of before they joined.
LINK = AcquaintanceLink(BEFORE_CARL, frozenset({CARL}), records=frozenset({"told-of-him"}))
ALL, THOSE_OF_GAMES = frozenset(PEOPLE), frozenset({ANNA, BEN})


def _on(*entries: LineageEntry) -> Any:
    return Lineage.of({ROW: entries}).to_json()


#: By the claim's id: what it rests on, and who may know it.
CASES: dict[str, tuple[dict[str, Any], frozenset[str]]] = {
    "said-in-friends": ({"origin_room": F, "lineage": _on(message(F))}, ALL),
    "said-in-games": ({"origin_room": G, "lineage": _on(message(G))}, THOSE_OF_GAMES),
    "friends-by-its-bare-id": ({"origin_room": FRIENDS}, ALL),
    "from-both": ({"origin_room": None, "lineage": _on(message(F), message(G))}, THOSE_OF_GAMES),
    "written-in-friends-from-games": (
        {"origin_room": F, "lineage": _on(message(G))}, THOSE_OF_GAMES),
    "said-in-annas-chat": ({"origin_room": CHAT, "lineage": _on(message(CHAT))}, {ANNA}),
    "from-annas-chat-and-friends": (
        {"origin_room": CHAT, "lineage": _on(message(CHAT), message(F))}, {ANNA}),
    "where-ben-was": (
        {"origin_room": None, "exposure": "location",
         "lineage": _on(LineageEntry("presence", BEN))}, ALL),
    "where-carl-was": (  # He tells nobody, and it is his own to hear.
        {"origin_room": None, "exposure": "location",
         "lineage": _on(LineageEntry("presence", CARL))}, {CARL}),
    "what-ben-played": ({"origin_room": None, "lineage": _on(LineageEntry("play", BEN))}, ALL),
    "a-post-of-bens": ({"origin_room": None, "lineage": _on(LineageEntry("social", BEN))}, ALL),
    "a-face-in-games": ({"origin_room": G, "lineage": _on(LineageEntry("face", BEN, G))},
                        THOSE_OF_GAMES),
    "a-picture-read-in-games": (
        {"origin_room": None,
         "lineage": _on(LineageEntry("perception", None, None, (message(G),)))}, THOSE_OF_GAMES),
    # A saved place is no claim, and what is concluded from one alone names no source.
    "from-no-source": ({"origin_room": None, "lineage": {}}, set()),
    "of-an-unplaced-source": (
        {"origin_room": None, "lineage": _on(LineageEntry("message", None, None))}, set()),
    "told-of-him": ({"origin_room": F, "lineage": _on(
        message(F), LineageEntry("acquaintance", BEFORE_CARL))}, THOSE_OF_GAMES),
    "from-a-room-of-nobody": ({"origin_room": "signal:fixture-gone"}, set()),
}


@dataclass
class World:
    scenario: Scenario
    bindings: FakeBindingStore
    access: IdentityAccess

    def move(self, rooms: dict[str, Iterable[str]]) -> None:
        """Who is in each room from now on."""
        self.scenario.policy = _policy(rooms)
        self.bindings, self.access = _identity(self.scenario)

    async def page(self, who: str, **asked: Any) -> list[dict[str, Any]]:
        rooms = [("signal", room.primary_id) for room in self.scenario.policy.rooms()
                 if who in (room.persons or ())]
        return list(await claims_page(self.scenario, UNIT, self.access).read(
            unit=UNIT, viewer=who, viewer_rooms=rooms, **asked))

    async def chat(self, who: str) -> set[str]:
        found = await self.scenario.service(access=self.access).search(
            ReadingRoom(PORTAL, who, LiveRoom(frozenset({who}))),
            RetrievalAnchors(kind="claim", exact_terms=("kept",)), BOUNDS,
            concerns=frozenset(), as_of=None, already_shown=frozenset(), now=AT)
        assert found.status in ("ok", "nothing_found"), found.cause
        return {row.graph_id for row in found.rows}


def _policy(rooms: dict[str, Iterable[str]]) -> Policy:
    held = tuple(
        Conversation("signal", frozenset({key}), frozenset(people), primary_id=key, unit=UNIT,
                     location=key == FRIENDS) for key, people in rooms.items())
    return Policy(held, _by_id={("signal", room.primary_id): room for room in held},
                  _primary=UNIT)


def _identity(scenario: Scenario) -> tuple[FakeBindingStore, IdentityAccess]:
    bindings, access = managed_member_access(
        scenario.persons, policy=scenario.policy, circles={"c": frozenset({ANNA, BEN})})

    async def links(_: str) -> tuple[AcquaintanceLink, ...]:
        return (LINK,)

    access.acquaintance_links = links
    return bindings, access


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    persons = Persons({who: PersonRef(who, who) for who in PEOPLE}, {})
    scenario = Scenario(engine, persons, _policy({FRIENDS: PEOPLE, GAMES: (ANNA, BEN)}))
    try:
        yield World(scenario, *_identity(scenario))
    finally:
        await engine.dispose()


async def _keep(world: World, cases: dict[str, Any] | None = None) -> None:
    for key, (planes, _) in (cases or CASES).items():
        await world.scenario.claim(key, **{
            "identities": list(PEOPLE), "exposure": "external", "part": "situation",
            "sort": "noticed", "content": {"text": f"kept {key}"}, **planes})


async def test_the_you_page_and_the_private_chat_give_one_answer(world) -> None:
    await _keep(world)
    for who in PEOPLE:
        shown = {claim["id"] for claim in await world.page(who)}
        assert shown == {key for key, (_, open_to) in CASES.items() if who in open_to}, who
        assert shown == await world.chat(who), who


async def test_a_post_of_somebody_who_lets_none_be_read_is_told_by_neither(world) -> None:
    await _keep(world, {key: CASES[key] for key in ("a-post-of-bens", "said-in-friends")})
    await world.access._bindings.set_social((BEN,), reading=False, set_by=BEN)
    for who in PEOPLE:
        assert [claim["id"] for claim in await world.page(who)] == ["said-in-friends"]
        assert await world.chat(who) == {"said-in-friends"}
    world.access._bindings.down = True
    with pytest.raises(RetrievalUnavailableError):
        await world.page(ANNA)


async def test_who_leaves_a_room_loses_what_came_from_it_and_who_joins_gains_it(world) -> None:
    await _keep(world)
    world.move({FRIENDS: (ANNA, BEN), GAMES: PEOPLE})
    shown = {claim["id"] for claim in await world.page(CARL)}
    assert "said-in-games" in shown and "said-in-friends" not in shown
    assert not {"from-both", "where-ben-was", "told-of-him"} & shown
    assert shown == await world.chat(CARL)
    world.move({FRIENDS: PEOPLE, GAMES: PEOPLE})
    shown = {claim["id"] for claim in await world.page(CARL)}
    assert {"said-in-games", "said-in-friends", "from-both", "where-ben-was"} <= shown
    assert "told-of-him" not in shown and shown == await world.chat(CARL)


async def test_what_is_closed_can_be_neither_disputed_nor_forgotten(world) -> None:
    await _keep(world)
    claims = claims_page(world.scenario, UNIT, world.access)
    for kind in ("dispute", "forget"):
        for key in ("said-in-games", "from-no-source", "where-ben-was"):
            acts = [who for who in PEOPLE if await claims.can_act(
                kind=kind, actor=who, unit=UNIT, claim_id=key, viewer_rooms=())]
            assert set(acts) == CASES[key][1], (kind, key)


async def test_hidden_claims_take_no_place_of_those_that_may_be_shown(world) -> None:
    await _keep(world, {f"hidden-{n}": ({"origin_room": G}, set()) for n in range(5)})
    await world.scenario.claim("open", identities=[CARL], exposure="external", origin_room=F,
                               asserted_at=AT.replace(year=2025))
    assert [claim["id"] for claim in await world.page(CARL, newest=1)] == ["open"]


async def test_somebody_whose_rooms_cannot_be_read_is_told_nothing_is_known_of_it(world) -> None:
    await _keep(world)
    assert await world.page(CARL)
    world.access._authority.down = True
    with pytest.raises(RetrievalUnavailableError):
        await world.page(CARL)
    with pytest.raises(RetrievalUnavailableError):
        await claims_page(world.scenario, UNIT, world.access).can_act(
            kind="dispute", actor=CARL, unit=UNIT, claim_id="said-in-friends", viewer_rooms=())


async def test_unread_circles_close_only_what_tells_where_somebody_was(world) -> None:
    await _keep(world, {"said-in-friends": CASES["said-in-friends"]})
    world.access._presence_accounts = Circles(None)
    assert [claim["id"] for claim in await world.page(CARL)] == ["said-in-friends"]
    await _keep(world, {"where-ben-was": CASES["where-ben-was"]})
    with pytest.raises(RetrievalUnavailableError):
        await world.page(CARL)


async def test_unread_circles_say_nothing_of_what_is_closed_whoever_shares(world) -> None:
    """That something is kept from Carl, or from somebody who may not write to Nora in private,
    is not told by a page that cannot be shown."""
    told = _on(message(G), LineageEntry("presence", BEN))
    await _keep(world, {"said-in-friends": CASES["said-in-friends"], "told-in-games": (
        {"origin_room": None, "exposure": "location", "lineage": told}, set())})
    world.access._presence_accounts = Circles(None)
    assert [claim["id"] for claim in await world.page(CARL)] == ["said-in-friends"]
    with pytest.raises(RetrievalUnavailableError):
        await world.page(ANNA)


async def test_what_is_closed_anyway_makes_no_page_unavailable(world) -> None:
    """Nobody can look who an acquaintance is. That leaves open whether what was told of one in
    Friends is his, and says nothing of what was told in Games, where he is not."""
    told = CASES["told-of-him"][0]["lineage"]
    world.access.acquaintance_links = None
    await _keep(world, {"said-in-friends": CASES["said-in-friends"],
                        "told-in-games": ({"origin_room": G, "lineage": told}, set())})
    assert [claim["id"] for claim in await world.page(CARL)] == ["said-in-friends"]
    await _keep(world, {"told-of-him": CASES["told-of-him"]})
    with pytest.raises(RetrievalUnavailableError):
        await world.page(CARL)


async def test_a_page_needs_somebody_who_signed_in(world) -> None:
    files = IdentityAccess(
        file_persons=world.scenario.persons, file_policy=replace(world.scenario.policy))
    with pytest.raises(RetrievalUnavailableError, match="member_access_unavailable"):
        await claims_page(world.scenario, UNIT, files).read(
            unit=UNIT, viewer=ANNA, viewer_rooms=[("signal", FRIENDS)])


async def test_a_cited_message_is_quoted_only_to_whom_it_may_be_shown(world) -> None:
    """A room is named, and what was said there quoted, only where the viewer is among its people
    now; a line of it that is held of them before they joined, or rests on more, is not."""
    await world.scenario.claim("noted", identities=list(PEOPLE), exposure="external",
                               origin_room=F)
    for key, planes in {
        "line": {}, "told-of-him": {}, "rests-on-games": {"lineage": _on(message(G))},
        "once-private": {"dm": True},
    }.items():
        await world.scenario.item(key, f"words of {key}", room=FRIENDS, person=ANNA,
                                  origin_room=F, exposure="external", **planes)
        await write_edge(world.scenario, "noted", key, "cites")
    await world.scenario.item("linked-in-games", "words of a link", room=FRIENDS, person=ANNA,
                              origin_room=F, exposure="external")
    await write_edge(world.scenario, "noted", "linked-in-games", "cites", origin_room=G)
    quoted = {}
    for who in PEOPLE:
        [claim] = await world.page(who)
        quoted[who] = {entry["ref"]: entry.get("text") for entry in claim["evidence"]}
    assert quoted[CARL] == {
        "line": "words of line", "rests-on-games": None, "once-private": None}
    assert quoted[ANNA] == quoted[BEN] == {
        "line": "words of line", "told-of-him": "words of told-of-him",
        "rests-on-games": "words of rests-on-games", "once-private": None,
        "linked-in-games": "words of a link"}


# ---- the same, with people, statements and suspension in the database ----------------------------

FRIENDS_AT = Scope(ScopeKind.ROOM, room_scope_id("signal", FRIENDS))


@pytest.fixture
async def managed(world) -> ManagedServices:
    """All three may view Friends, and all but Ben may talk with Nora in private."""
    engine = world.scenario.engine
    services = ManagedServices(
        SqlBindingStore(engine), SqlStatementRecord(engine), FakeGrantStore(),
        FakeTopologySource(rooms={FRIENDS_AT.id: (UNIT, False)}, units={UNIT}, primary_unit=UNIT),
        FakeIdentityRegistry(), FakeLinkRequests())
    for who in PEOPLE:
        await services.bindings.register(
            person=ManagedPerson(who, PersonLifecycle.ACTIVE, display_name=who),
            account=ManagedAccount(str(uuid4()), who, "signal", frozenset({
                Identifier("signal", "uuid", who)}), AccountState.BOUND))
    room = await services.topology.address_of(FRIENDS_AT)
    await services.statements.change(operation_id="fixture-access", add=[
        *(allow(who, Action.VIEW, room) for who in PEOPLE),
        *(allow(who, Action.DIRECT, unit_address(UNIT)) for who in (ANNA, CARL))])
    assert (await services.authority.publish()).status is OutcomeStatus.COMPLETE

    async def nobody(_: str) -> tuple[AcquaintanceLink, ...]:
        return ()

    services.access.acquaintance_links = nobody
    await _keep(world, {"said-in-friends": CASES["said-in-friends"], "said-in-games":
                        CASES["said-in-games"], **{f"said-to-her-by-{who}": (
                            {"origin_room": f"{PORTAL}:{who}"}, set()) for who in PEOPLE}})
    return services


async def _shown_to(world: World, services: ManagedServices, who: str) -> set[str]:
    return {claim["id"] for claim in await claims_page(
        world.scenario, UNIT, services.access).read(unit=UNIT, viewer=who, viewer_rooms=())}


async def test_a_page_goes_by_the_recorded_people_and_statements(world, managed) -> None:
    assert await _shown_to(world, managed, ANNA) == {"said-in-friends", f"said-to-her-by-{ANNA}"}
    assert await _shown_to(world, managed, BEN) == {"said-in-friends"}, "without `direct`"
    assert await _shown_to(world, managed, CARL) == {"said-in-friends", f"said-to-her-by-{CARL}"}
    await managed.bindings.set_lifecycle(person_id=CARL, lifecycle=PersonLifecycle.SUSPENDED)
    assert await _shown_to(world, managed, CARL) == set()
    assert await _shown_to(world, managed, "fixture-nobody") == set()
    managed.grants.down = True
    for who in (ANNA, BEN):
        with pytest.raises(RetrievalUnavailableError):
            await _shown_to(world, managed, who)


async def test_unread_circles_take_no_page_from_who_may_not_write_in_private(
    world, managed,
) -> None:
    managed.access._presence_accounts = Circles(None)
    assert await _shown_to(world, managed, BEN) == {"said-in-friends"}


async def test_a_private_chat_that_could_not_be_asked_about_is_unavailable(world) -> None:
    await _keep(world, {"said-in-friends": CASES["said-in-friends"]})
    world.access._authority.direct_down = True
    for circles in (Circles({}), Circles(None)):
        world.access._presence_accounts = circles
        with pytest.raises(RetrievalUnavailableError):
            await world.page(ANNA)
