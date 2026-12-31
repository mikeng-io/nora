"""Every row of the example in `docs/design/principles.md`, asked of the check that every read of
the graph passes, with who may read decided from a policy as it is at run time. Placeholders."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.clearance import for_oneself, for_room, people_of
from nora.domain.graph_registration import source_lineage
from nora.domain.lineage import (
    PORTAL,
    ROW,
    Lineage,
    LineageEntry,
    LiveRoom,
    RenderRoom,
    RoomFacts,
    message,
    own_room_lineage,
    unresolved,
)
from nora.domain.managed import CheckResult, Verdict
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.domain.retrieval import ReadingRoom
from nora.persons import Persons
from nora.policy import Conversation, Policy

ANNA, BEN, CARL, DORA = "anna", "ben", "carl", "dora"
UNIT = "unit"
FRIENDS, GAMES, ALONE, ELSEWHERE = "friends", "games", "alone", "elsewhere"
PEOPLE = {FRIENDS: {ANNA, BEN, CARL}, GAMES: {ANNA, BEN}, ALONE: {ANNA}, ELSEWHERE: {ANNA, BEN}}
F, G, A = f"signal:{FRIENDS}", f"signal:{GAMES}", f"{PORTAL}:{ANNA}"
BEFORE = "anna-before"
#: The readers by the names that a test reads them by.
READERS = {"friends": FRIENDS, "games": GAMES, "anna": ANNA, "carl": CARL}
#: The platform was not asked who is there.
UNASKED = LiveRoom(frozenset({"nobody asked"}))
ALL = {"friends", "games", "anna", "carl"}
THOSE_OF_GAMES, ANNAS_OWN = {"games", "anna"}, {"anna"}


def _access(
    people: dict[str, set[str]] = PEOPLE, *, on: Iterable[str] = (), unnamed: Iterable[str] = (),
    circles: tuple[frozenset[str], ...] = (), suspended: Iterable[str] = (),
    links: tuple[AcquaintanceLink, ...] | None = (), opened: Iterable[str] = (),
) -> RetrievalAccess:
    rooms = tuple(
        Conversation("signal", frozenset({key}), None if key in opened else frozenset(names),
                     primary_id=key,
                     unit="other" if key == ELSEWHERE else UNIT, location=key in on)
        for key, names in people.items())
    policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms}, _primary=UNIT,
                    dm_persons=frozenset({ANNA, BEN, CARL, DORA}))
    persons = Persons({who: PersonRef(who, who.title()) for who in (ANNA, BEN, CARL, DORA)},
                      {}, _subject_aliases={BEFORE: ANNA}, _suspended=frozenset(suspended))
    access = IdentityAccess.for_files(persons, policy)

    async def read(unit: str) -> tuple[AcquaintanceLink, ...]:
        if links is None:
            raise OSError("nobody could look")
        return links if unit == UNIT else ()

    access.acquaintance_links = read
    lineage = LineagePolicy.from_policy(policy, access=access)
    return RetrievalAccess(access, replace(lineage, circles=circles, rooms=tuple(
        replace(r, persons=None, present=r.persons, unnamed=True)
        if r.primary_id in unnamed else r for r in lineage.rooms)))


async def _asks(
    key: str, *, live: LiveRoom | None = None, people: dict[str, set[str]] = PEOPLE,
    on: Iterable[str] = (), unnamed: Iterable[str] = (),
    circles: tuple[frozenset[str], ...] = (), suspended: Iterable[str] = (),
    links: tuple[AcquaintanceLink, ...] | None = (), opened: Iterable[str] = (), **stated: Any,
) -> bool:
    platform = PORTAL if key in (ANNA, CARL, DORA, BEFORE) else "signal"
    present = live or LiveRoom(frozenset(people.get(key, {key})), unnamed=int(key in unnamed))
    asked = _access(people, on=on, unnamed=unnamed, circles=circles, suspended=suspended,
                    links=links, opened=opened)
    target, scope, _ = await asked.authority(
        ReadingRoom(platform, key, None if present is UNASKED else present), frozenset(), None)
    return _shown(target, scope, **stated)


def _shown(_, scope, *, origin=None, lineage: Any = (), source="claim", pointer=False,
           record=None):
    raw = lineage.to_json() if isinstance(lineage, Lineage) else lineage
    return scope.clearance.permits(
        raw if raw != () else {}, origin=origin, source=source, pointer=pointer, record=record)


async def _open_to(**stated: Any) -> set[str]:
    return {name for name, key in READERS.items() if await _asks(key, **stated)}


def _from(*rooms: str) -> Lineage:
    return Lineage.of({ROW: [message(room) for room in rooms]})


def _said(room: str, *, dm: bool = False) -> dict[str, Any]:
    """Words said in `room`, as the graph stores what is drawn from them."""
    return {"origin": room, "lineage": source_lineage(
        "messages", origin=room, lineage=Lineage(), unit_pass=False, is_dm=dm)}


@pytest.mark.parametrize(("known", "rooms"), [
    (_said(F), ALL),
    (_said(G), THOSE_OF_GAMES),
    (_said(A, dm=True), ANNAS_OWN),
    ({"lineage": _from(F, G)}, THOSE_OF_GAMES),
    ({"origin": G, "source": "nora_act_outcome"}, THOSE_OF_GAMES),
    ({"origin": G, "lineage": _from(G)}, THOSE_OF_GAMES),
    ({"source": "presence_places"}, ALL),
    ({"source": "social_item"}, ALL),
], ids=["Friends", "Games", "a private chat", "a conclusion from both", "a job done in Games",
        "how people talk in Games", "a place saved for the unit", "a member's post"])
async def test_the_example_of_the_principles_holds(known, rooms) -> None:
    assert await _open_to(**known) == rooms


@pytest.mark.parametrize("source", [
    "nora_act_outcome", "graph_deed", "intention_stop", "platform_observation",
    "platform_object_state"])
async def test_what_is_concluded_from_what_was_done_in_a_room_is_as_open_as_that(source) -> None:
    def of(**stated: Any) -> Lineage:
        return source_lineage(source, **{
            "origin": G, "lineage": Lineage(), "unit_pass": False, **stated})

    assert await _open_to(origin=G, source=source) == THOSE_OF_GAMES
    assert await _open_to(origin=G, lineage=of()) == THOSE_OF_GAMES
    assert await _open_to(lineage=of(unit_pass=True)) == THOSE_OF_GAMES
    # In a private chat it is its holder's, and what already names its sources keeps them.
    assert await _open_to(origin=A, lineage=of(origin=A, is_dm=True)) == ANNAS_OWN
    assert await _open_to(origin=G, lineage=of(lineage=_from(F, G))) == THOSE_OF_GAMES
    assert await _open_to(lineage=of(origin=None, unit_pass=True)) == set()


@pytest.mark.parametrize("source", ["messages", "claim", "graph_exchange", "graph_deed"])
async def test_every_private_chat_of_one_identity_is_open_to_it_and_to_nobody_else(source) -> None:
    for room in (A, f"{PORTAL}:{BEFORE}"):
        for stated in ({}, _said(room, dm=True)["lineage"]):
            known = {"origin": room, "lineage": stated, "source": source}
            assert await _open_to(**known) == ANNAS_OWN
            assert not await _asks(ALONE, **known), "a group stays a group, however small"


async def test_who_joins_a_private_chat_hears_what_they_may_know_and_what_is_said_there() -> None:
    joined = LiveRoom(frozenset({ANNA, CARL}))
    assert await _asks(ANNA, live=joined, origin=A)
    assert await _asks(ANNA, live=joined, origin=F), "Carl was there too"
    assert not await _asks(ANNA, live=joined, origin=G)
    assert await _asks(BEFORE, live=joined, origin=F), "whatever id it was opened with"


@pytest.mark.parametrize("cited", [
    _from(F),
    Lineage.of({ROW: [LineageEntry("perception", None, G, (message(F),))]}),
    Lineage.of({ROW: [LineageEntry("perception", None, None, (message(F),))]}),
])
async def test_the_room_a_row_was_written_in_always_counts(cited) -> None:
    assert await _open_to(origin=G, lineage=cited) == THOSE_OF_GAMES
    assert await _open_to(origin=A, lineage=cited) == ANNAS_OWN


@pytest.mark.parametrize("entry", [
    ["message", None, None], ["unresolved", None, None], ["something new", None, None],
    ["perception", None, None], ["message", None, None, [["message", None, F]]], ["message"], "x",
])
async def test_a_source_that_cannot_be_placed_keeps_the_row_in_its_room(entry) -> None:
    raw = [["message", None, F], entry]
    assert await _open_to(origin=F, lineage=raw) == {"friends"}
    assert await _open_to(lineage=raw) == set()


@pytest.mark.parametrize("raw", ["garbage", 5, {"row": []}, {"row": "x"}])
async def test_sources_that_cannot_be_read_keep_the_row_in_its_room(raw) -> None:
    assert await _open_to(origin=F, lineage=raw) == {"friends"}
    assert await _open_to(lineage=raw) == set()


async def test_a_kind_nobody_wrote_a_rule_for_stays_in_the_room_it_names() -> None:
    assert await _open_to(lineage=[["something new", None, F]]) == {"friends"}
    assert await _open_to(lineage=[["perception", None, F]]) == {"friends"}
    assert await _open_to(origin=F, lineage=own_room_lineage(F, (ROW,))) == {"friends"}


@pytest.mark.parametrize("source", ["claim", "entity", "nora_act", "nora_pass_output", "messages"])
async def test_a_row_that_says_nothing_of_where_it_is_from_is_shown_to_nobody(source) -> None:
    assert await _open_to(source=source) == set()


async def test_a_link_is_read_with_its_ends_and_a_pointer_only_names() -> None:
    assert await _open_to(source="edge") == ALL
    assert await _open_to(source="edge", origin=G) == THOSE_OF_GAMES
    assert await _open_to(source="entity", pointer=True) == ALL
    assert await _open_to(source="entity", pointer=True, origin=G) == ALL
    assert await _open_to(source="entity", pointer=True, origin=A) == ANNAS_OWN


async def test_nothing_crosses_units() -> None:
    there = f"signal:{ELSEWHERE}"
    assert await _asks(ELSEWHERE, origin=there) and not await _asks(ELSEWHERE, origin=F)
    assert await _open_to(origin=there) == set()


@pytest.mark.parametrize("live", [
    LiveRoom(frozenset({ANNA, BEN}), unnamed=1), LiveRoom(frozenset({ANNA, BEN}), available=False),
    LiveRoom(frozenset({ANNA}), degraded=True), LiveRoom(frozenset()),
])
async def test_with_somebody_unknown_only_the_room_itself_is_open(live) -> None:
    assert await _asks(GAMES, live=live, origin=G)
    assert not await _asks(GAMES, live=live, origin=F)
    assert not await _asks(GAMES, live=live, source="social_item")


async def test_whoever_was_seen_in_the_room_counts_with_whom_it_names() -> None:
    assert not await _asks(FRIENDS, live=LiveRoom(frozenset({ANNA, BEN})), origin=G)
    joined = LiveRoom(frozenset({ANNA, BEN, DORA}))
    assert not await _asks(GAMES, live=joined, origin=F)
    assert not await _asks(GAMES, live=joined, source="social_item"), "Dora is in no room"


async def test_a_web_chat_of_somebody_in_no_room_of_the_unit_knows_nothing_of_it() -> None:
    assert await _asks(DORA, origin=f"{PORTAL}:{DORA}")
    for known in ({"origin": F}, {"source": "social_item"}, {"source": "presence_places"},
                  {"origin": F, "source": "entity", "pointer": True}):
        assert not await _asks(DORA, **known)


@pytest.mark.parametrize("person", [ANNA, BEFORE, CARL, DORA])
async def test_ones_own_pages_show_what_ones_private_chat_may(person) -> None:
    asked = _access(on={GAMES}, circles=SHARING)
    readers = Readers(asked.access, asked._lineage)
    _, chat = await readers.clearance_for(
        PORTAL, person, LiveRoom(frozenset({ANNA if person == BEFORE else person})))
    _, page = await readers.clearance_of(person, UNIT)
    assert page == chat
    _, away = await readers.clearance_of(person, "other")
    opened = {key for key in (FRIENDS, GAMES, ELSEWHERE, ANNA) if any(
        f"{platform}:{key}" in away.rooms for platform in ("signal", PORTAL))}
    assert opened == ({ELSEWHERE} if person in (ANNA, BEFORE) else set())


async def test_a_suspended_person_or_nobody_known_is_shown_nothing_on_a_page() -> None:
    asked = _access(on={GAMES}, circles=SHARING, suspended={ANNA})
    readers = Readers(asked.access, asked._lineage)
    for person in (ANNA, BEFORE, "nobody"):
        _, page = await readers.clearance_of(person, UNIT)
        assert (page.rooms, page.here, page.groups, page.unit) == (set(), set(), set(), False)
        assert page.oneself is None and not page.locates((ANNA,))


@pytest.mark.parametrize("verdict", [Verdict.DENIED, Verdict.UNAVAILABLE])
async def test_a_page_keeps_a_private_chat_from_who_may_not_use_one(verdict, monkeypatch) -> None:
    asked = _access()
    readers = Readers(asked.access, asked._lineage)

    async def check(**question: Any) -> CheckResult:
        assert question == {
            "scope": Scope(ScopeKind.UNIT, UNIT), "person_id": ANNA, "permit": "direct"}
        return CheckResult(verdict)

    monkeypatch.setattr(asked.access, "check", check)
    _, page = await readers.clearance_of(ANNA, UNIT)
    assert not page.here and A not in page.rooms and {F, G} <= page.rooms
    assert page.unread is (verdict is Verdict.UNAVAILABLE)


@pytest.mark.parametrize("fault", ["unknown_members", "circles_unread"])
async def test_a_page_says_that_a_list_was_not_read(fault, monkeypatch) -> None:
    asked = _access()
    read = LineagePolicy.read_unit

    async def failing(self: LineagePolicy, unit: str) -> RenderRoom:
        return replace(await read(self, unit), **{fault: True})

    monkeypatch.setattr(LineagePolicy, "read_unit", failing)
    assert (await Readers(asked.access, asked._lineage).clearance_of(ANNA, UNIT))[1].location_unread


@pytest.mark.parametrize("source", ["claim", "edge", "presence_stays"])
async def test_where_somebody_was_themselves_is_theirs_in_every_private_chat(source) -> None:
    raw = _whereabouts(ANNA)
    for origin in (None, A):
        assert await _asks(ANNA, origin=origin, lineage=raw, source=source)
    assert not await _asks(ANNA, origin=f"{PORTAL}:{CARL}", lineage=raw, source=source)
    assert not await _asks(ANNA, lineage=_whereabouts(BEN), source=source)
    assert not await _asks(ANNA, lineage=_whereabouts(ANNA, BEN), source=source)
    assert not await _asks(CARL, lineage=raw, source=source), "no group of theirs has it on"


# ---- a room where anyone may look: its people are every identity Nora knows ---------------------

PLAZA = "plaza"
P = f"signal:{PLAZA}"
#: Anna and Dora are in it, and Dora is in no room that names her.
WITH_PLAZA: dict[str, Any] = {
    "people": {**PEOPLE, PLAZA: {ANNA, DORA}}, "opened": {PLAZA}, "on": {FRIENDS, PLAZA},
    "circles": (frozenset({ANNA, BEN, DORA}),)}


@pytest.mark.parametrize(("known", "rooms", "dora"), [
    (_said(P), ALL, True), ({"origin": P}, ALL, True), ({"lineage": _from(P, F)}, ALL, False),
    ({"lineage": _from(P, G)}, THOSE_OF_GAMES, False), (_said(F), ALL, False),
], ids=["said there", "written there", "with Friends", "with Games", "said in Friends"])
async def test_what_is_from_a_room_where_anyone_may_look_is_open_to_everybody_known(
    known, rooms, dora,
) -> None:
    assert await _open_to(**known, **WITH_PLAZA) == rooms
    assert await _asks(DORA, **known, **WITH_PLAZA) is dora
    joined = LiveRoom(frozenset({ANNA, BEN, CARL, DORA}))
    assert await _asks(FRIENDS, live=joined, **known, **WITH_PLAZA) is (
        rooms == ALL), "with Dora in Friends, where its own words stay"


async def test_a_room_where_anyone_may_look_hears_nothing_of_a_room_that_names_its_people() -> None:
    for known in ({"origin": F}, {"origin": G}, {"origin": A}, {"source": "social_item"},
                  {"lineage": _played(BEN)}):
        assert not await _asks(PLAZA, **known, **WITH_PLAZA), known
    assert await _asks(PLAZA, origin=P, **WITH_PLAZA)
    park = {**WITH_PLAZA, "people": {**WITH_PLAZA["people"], "park": {ANNA}},
            "opened": {PLAZA, "park"}}
    assert not await _asks(PLAZA, origin="signal:park", **park), "nor of another such room"
    assert await _asks(FRIENDS, origin="signal:park", **park)


@pytest.mark.parametrize("live", [
    LiveRoom(frozenset({ANNA, BEN}), unnamed=1), LiveRoom(frozenset({ANNA}), degraded=True),
    LiveRoom(frozenset({ANNA, BEN}), available=False), LiveRoom(frozenset())])
async def test_somebody_unknown_there_closes_what_is_from_a_room_where_anyone_may_look(
    live,
) -> None:
    assert not await _asks(GAMES, live=live, origin=P, **WITH_PLAZA)
    assert not await _asks(ANNA, live=LiveRoom(frozenset({ANNA}), 1), origin=P, **WITH_PLAZA)


async def test_a_room_where_anyone_may_look_opens_its_words_and_nothing_of_the_unit() -> None:
    """Whom an open room lets in is not in the unit, and tells there of nobody's whereabouts."""
    for known in ({"source": "social_item"}, {"source": "presence_places"},
                  {"lineage": _played(BEN)}, {"lineage": _whereabouts(ANNA)},
                  {"origin": P, "lineage": _whereabouts(ANNA)},
                  {"origin": F, "source": "entity", "pointer": True}):
        assert not await _asks(DORA, **known, **WITH_PLAZA), known
    named = {**WITH_PLAZA, "opened": (), "people": {**PEOPLE, PLAZA: set()}}
    joined = PEOPLE[FRIENDS] | {DORA}  # A guest there, whom the open room lets in.
    for key, there in ((FRIENDS, joined), *(
            (key, PEOPLE.get(key, {key})) for key in (FRIENDS, GAMES, ANNA, CARL, DORA))):
        given = []
        for world in (WITH_PLAZA, named):
            asked = _access(**world)
            platform = PORTAL if key in (ANNA, CARL, DORA) else "signal"
            given.append((await Readers(asked.access, asked._lineage).clearance_for(
                platform, key, LiveRoom(frozenset(there))))[1])
        opened, closed = given
        assert opened.rooms == closed.rooms | {PLAZA, P} and opened.open_to_anyone == {PLAZA, P}
        assert replace(opened, rooms=closed.rooms, open_to_anyone=frozenset()) == closed, key


async def test_a_list_that_was_not_read_is_never_taken_for_a_room_where_anyone_may_look() -> None:
    plaza = RoomFacts("signal", frozenset({PLAZA}), UNIT, None, primary_id=PLAZA,
                      anyone=frozenset({ANNA, BEN, CARL}))
    here = RoomFacts("signal", frozenset({GAMES}), UNIT, frozenset({ANNA, BEN}), primary_id=GAMES)
    target = RenderRoom(here, rooms=(here, plaza), live=LiveRoom(frozenset({ANNA, BEN})))
    for changed, opened, unread in (
            (target, True, False),
            (replace(target, unknown_members=True, rooms=(here, replace(plaza, anyone=None))),
             False, True),
            (replace(target, rooms=(here, replace(plaza, anyone=frozenset({CARL})))),
             False, False)):
        for given in (for_room(changed), for_oneself(changed, ANNA, frozenset())):
            assert (P in given.rooms, given.unread) == (opened, unread)


async def test_what_was_held_of_somebody_is_closed_to_them_where_anyone_may_look_too() -> None:
    links = (AcquaintanceLink("entity:known", frozenset({CARL})),)
    told = {"origin": P, "lineage": Lineage.of({ROW: [
        message(P), LineageEntry("acquaintance", "entity:known")]}), "links": links}
    assert await _open_to(**told, **WITH_PLAZA) == THOSE_OF_GAMES


# ---- location, play and strangers: one table for a room, for oneself and for Nora alone --------

EVENING = (ANNA, BEN)
SHARING = (frozenset({ANNA, BEN}),)
WITH_STRANGER = LiveRoom(frozenset({ANNA, BEN, CARL}), unnamed=1)


def _whereabouts(*people: str) -> Lineage:
    return Lineage.of({ROW: [LineageEntry("presence", who) for who in people]})


def _played(*people: str) -> Lineage:
    return Lineage.of({ROW: [LineageEntry("play", who) for who in people]})


@pytest.mark.parametrize("source", ["claim", "presence_stays", "rollup_colocation"])
async def test_an_evening_is_told_where_location_is_on_and_in_the_private_chats_of_its_people(
        source) -> None:
    """The two last rows of the example: location is on in Friends alone."""
    on = {"on": {FRIENDS}, "circles": SHARING, "source": source, "lineage": _whereabouts(*EVENING)}
    assert await _open_to(**on) == {"friends", "anna", "carl"}
    assert await _open_to(**{**on, "on": set()}) == set()
    for origin in (None, F):
        assert await _asks(FRIENDS, live=WITH_STRANGER, origin=origin, **on)
        assert not await _asks(FRIENDS, live=WITH_STRANGER, origin=origin, **{**on, "on": set()})


@pytest.mark.parametrize("live", [
    WITH_STRANGER, LiveRoom(frozenset({ANNA, BEN, DORA})),
    LiveRoom(frozenset({ANNA, BEN}), unnamed=9),
], ids=["one unknown", "in no room of the unit", "mostly unknown"])
async def test_a_stranger_closes_no_location_of_who_shares_it_in_the_room(live) -> None:
    """It counts as something they said there, and nobody need be registered to have heard it."""
    circles = (frozenset({ANNA, BEN, "erin"}),)
    on = {"live": live, "circles": circles, "on": {FRIENDS}}
    assert await _asks(FRIENDS, lineage=_whereabouts(*EVENING), **on)
    assert await _asks(FRIENDS, source="presence_places", **on)
    assert not await _asks(FRIENDS, lineage=_whereabouts("erin"), **on), "she shares it elsewhere"
    assert not await _asks(FRIENDS, lineage=_whereabouts(CARL), **on), "and he with nobody"
    for known in ({"source": "social_item"}, {"lineage": _played(BEN)}, {"origin": G}):
        assert not await _asks(FRIENDS, **known, **on)


@pytest.mark.parametrize("live", [
    UNASKED, LiveRoom(frozenset({ANNA, BEN}), available=False), LiveRoom(frozenset()),
    LiveRoom(frozenset({ANNA, BEN}), degraded=True)], ids=["unasked", "down", "empty", "in part"])
async def test_location_is_not_told_where_it_could_not_be_read_who_is_there(live) -> None:
    on = {"live": live, "circles": SHARING, "on": {FRIENDS}}
    assert not await _asks(FRIENDS, lineage=_whereabouts(ANNA), **on)


async def test_a_room_of_strangers_alone_is_told_where_nobody_is() -> None:
    on = {"people": {**PEOPLE, FRIENDS: set()}, "circles": SHARING, "on": {FRIENDS}}
    live = LiveRoom(frozenset(), unnamed=4)
    assert not await _asks(FRIENDS, live=live, lineage=_whereabouts(ANNA), **on)
    assert not await _asks(FRIENDS, live=live, source="presence_places", **on)


async def test_a_room_open_to_anyone_is_told_by_its_switch() -> None:
    """Its people are never all named, which is no fault of a list."""
    access = _access(on={FRIENDS}, circles=SHARING)
    lineage = access._readers.lineage
    here = replace(next(r for r in lineage.rooms if r.primary_id == FRIENDS), persons=None)
    live = LiveRoom(frozenset({ANNA, BEN}), unnamed=40)
    for unread, unnamed, told in ((False, False, True), (True, False, False), (True, True, True)):
        here = replace(here, unnamed=unnamed)
        target = RenderRoom(here, rooms=(here,), circles=SHARING, live=live, unknown_members=unread)
        assert for_room(target).permits(
            _whereabouts(ANNA).to_json(), origin=None, source="claim") is told


@pytest.mark.parametrize(("fault", "unread"), [
    ({}, False), ({"unknown_members": True}, True), ({"circles_unread": True}, False),
    ({"live": None}, True), ({"live": LiveRoom(frozenset({ANNA}), available=False)}, True),
    ({"live": LiveRoom(frozenset({ANNA}), degraded=True)}, True),
    ({"live": LiveRoom(frozenset())}, True), ({"live": LiveRoom(frozenset(), unnamed=2)}, False),
], ids=["all read", "a room's people", "who shares", "not asked", "the list", "the sender alone",
        "an empty list", "strangers alone"])
def test_a_clearance_says_that_a_list_it_rests_on_was_not_read(fault, unread) -> None:
    here = RoomFacts("signal", frozenset({FRIENDS}), UNIT, frozenset({ANNA, BEN}),
                     primary_id=FRIENDS, location=True, present=frozenset({ANNA, BEN}))
    target = RenderRoom(here, rooms=(here,), live=LiveRoom(frozenset({ANNA, BEN})))
    target = replace(target, **fault)
    assert for_room(target).unread is unread
    assert for_oneself(target, ANNA, frozenset()).unread is (unread and "live" not in fault)
    assert target.with_live(target.live).circles_unread is target.circles_unread
    for given in (for_room(target), for_oneself(target, ANNA, frozenset())):
        assert (given.could_tell is not None) is target.circles_unread
        assert given.location_unread is (given.unread or target.circles_unread)


@pytest.mark.parametrize(("origin", "about", "unsure"), [
    (None, (BEN,), True), (F, (BEN,), True), (G, (BEN,), False), (None, (DORA,), False),
], ids=["of who is there", "told there", "told where Carl is not", "of who is not there"])
def test_what_is_closed_whoever_shares_is_not_unsure(origin, about, unsure) -> None:
    friends = RoomFacts("signal", frozenset({FRIENDS}), UNIT, frozenset({ANNA, BEN, CARL}),
                        primary_id=FRIENDS, location=True)
    target = RenderRoom(RoomFacts("", frozenset(), UNIT, frozenset()), rooms=(friends,), links=())
    raw = _whereabouts(*about).to_json()
    for unread in (True, False):
        given = for_oneself(replace(target, circles_unread=unread), CARL, frozenset())
        assert not given.permits(raw, origin=origin, source="claim")
        assert given.unsure(raw, origin=origin, source="claim") is (unread and unsure)


@pytest.mark.parametrize("there", [{ANNA}, set()], ids=["somebody known", "strangers alone"])
def test_a_saved_place_is_unsure_only_where_somebody_known_could_tell_where_they_are(there) -> None:
    here = RoomFacts("signal", frozenset({FRIENDS}), UNIT, None, primary_id=FRIENDS, location=True,
                     present=frozenset(there), unnamed=True)
    given = for_room(RenderRoom(here, rooms=(here,), links=(), circles_unread=True,
                                live=LiveRoom(frozenset(there), unnamed=1)))
    assert given.unsure(None, origin=None, source="presence_places") is bool(there)


async def test_only_who_shares_it_and_is_there_is_located() -> None:
    """Whom somebody shares with elsewhere says nothing of who may hear it here."""
    on = {"on": {FRIENDS}, "circles": SHARING}
    assert await _open_to(lineage=_whereabouts(ANNA, CARL), **on) == {"carl"}, (
        "Carl shares with nobody, and may hear of himself and Anna")
    assert await _open_to(lineage=_whereabouts(DORA), on={FRIENDS},
                          circles=(frozenset({DORA, ANNA}),)) == set(), "not with those there"
    everyone = {"circles": (frozenset({ANNA, BEN, CARL, DORA}),), "on": {FRIENDS, GAMES}}
    assert await _open_to(lineage=_whereabouts(DORA), **everyone) == set(), "she is in no room"
    assert await _open_to(lineage=_whereabouts(CARL), **everyone) == ALL, (
        "both in Games were in Friends, where he shares it")
    left = LiveRoom(frozenset({ANNA, BEN}))
    assert not await _asks(FRIENDS, live=left, lineage=_whereabouts(CARL), **everyone), "he left"


@pytest.mark.parametrize(("on", "people", "told"), [
    ({FRIENDS, GAMES}, PEOPLE, True),
    ({GAMES}, PEOPLE, False),
    ({FRIENDS}, PEOPLE, False),
    ({FRIENDS, GAMES}, {**PEOPLE, FRIENDS: {ANNA, CARL}}, False),
], ids=["on in both", "off where he is", "off here", "somebody here was not there"])
async def test_location_told_in_one_room_comes_up_in_another_as_words_do(on, people, told) -> None:
    where = {"on": on, "people": people, "circles": (frozenset({CARL}),)}
    assert await _asks(GAMES, lineage=_whereabouts(CARL), **where) is told
    if {FRIENDS, GAMES} <= on:
        assert await _asks(GAMES, origin=F, people=people) is told
        stranger = LiveRoom(frozenset({ANNA, BEN}), unnamed=1)
        assert not await _asks(GAMES, live=stranger, lineage=_whereabouts(CARL), **where)


@pytest.mark.parametrize("unnamed", [0, 1])
async def test_who_may_look_at_a_room_without_being_in_it_says_nothing_there(unnamed) -> None:
    """Dora may view it, as an administrator may. The room and its people hear of Anna alone."""
    here = RoomFacts("signal", frozenset({FRIENDS}), UNIT, frozenset({ANNA, BEN, DORA}),
                     location=True, primary_id=FRIENDS, present=frozenset({ANNA, BEN}))
    # Read in the background nobody is asked who is there: all who may look are its readers.
    recorded = LiveRoom(frozenset({ANNA, BEN, DORA}), unnamed, recorded=True)
    for live in (LiveRoom(frozenset({ANNA, BEN}), unnamed), recorded):
        target = RenderRoom(here, rooms=(here,), circles=(frozenset({ANNA, BEN, DORA}),), live=live)
        for clearance in (for_room(target), for_oneself(target, BEN, frozenset())):
            assert clearance.locates({ANNA}) and not clearance.locates({DORA})


async def test_a_private_chat_hears_nothing_of_a_group_its_holder_is_not_in() -> None:
    where = {"lineage": _whereabouts(BEN), "on": {GAMES}, "circles": SHARING}
    assert await _asks(ANNA, **where) and not await _asks(CARL, **where)


async def test_a_saved_place_is_named_to_a_stranger_only_where_somebody_there_shares() -> None:
    for circles, told in ((SHARING, True), ((frozenset({DORA}),), False), ((), False)):
        assert await _asks(FRIENDS, live=WITH_STRANGER, source="presence_places", on={FRIENDS},
                           circles=circles) is told
    outsider = LiveRoom(frozenset({DORA}), unnamed=1)  # shares it, and is in no room of the unit
    where = {"live": outsider, "on": {FRIENDS}, "circles": (frozenset({DORA}),)}
    assert not await _asks(FRIENDS, source="presence_places", **where)
    assert await _asks(FRIENDS, lineage=_whereabouts(DORA), **where), "she tells it here herself"


async def test_a_position_that_names_nobody_is_told_to_nobody() -> None:
    _, unit, _ = await _access().authority(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), frozenset(), None)
    for raw in ([["presence", "", None]], [["presence", None, None]]):
        assert await _open_to(lineage=raw, on={FRIENDS}, circles=SHARING) == set()
        assert not unit.clearance.permits(raw, origin=None, source="claim")


async def test_what_is_about_two_people_needs_one_group_that_may_hear_of_both() -> None:
    """In her private chat Anna hears what one of her groups could, and not a sum of two."""
    people = {FRIENDS: {ANNA, CARL}, GAMES: {ANNA, BEN}}
    asked = {"people": people, "on": {FRIENDS, GAMES},
             "circles": (frozenset({CARL}), frozenset({BEN}))}
    for who, shown in (((BEN,), True), ((CARL,), True), ((BEN, CARL), False)):
        assert await _asks(ANNA, lineage=_whereabouts(*who), **asked) is shown


async def test_a_post_is_the_units_and_what_names_nobody_is_nobodys() -> None:
    posted = Lineage.of({ROW: [LineageEntry("social", BEN)]})
    assert await _open_to(lineage=posted) == ALL
    assert not await _asks(FRIENDS, live=WITH_STRANGER, lineage=posted)
    assert not await _asks(DORA, lineage=posted)
    for kind in ("social", "presence"):
        unnamed = Lineage.of({ROW: [LineageEntry(kind)]})
        assert await _open_to(lineage=unnamed, on={FRIENDS}, circles=SHARING) == set()


async def test_play_is_the_units_and_has_no_switch() -> None:
    known = {"source": "activity_session", "lineage": _played(ANNA, BEN)}
    assert await _open_to(**known) == ALL
    assert not await _asks(FRIENDS, live=WITH_STRANGER, **known)
    assert not await _asks(DORA, **known)
    assert not await _asks(FRIENDS, source="activity_session", lineage=_played(None))
    assert await _asks(DORA, source="activity_session", lineage=_played(DORA)), "her own"


async def test_a_stranger_closes_nothing_in_the_private_chats_of_who_is_in_that_group() -> None:
    stranger = {"unnamed": {FRIENDS}, "on": {FRIENDS}, "circles": SHARING}
    for known in ({"origin": F}, {"lineage": _whereabouts(*EVENING)}, {"lineage": _played(BEN)},
                  {"source": "presence_places"}):
        for chat in (ANNA, CARL):
            assert await _asks(chat, **known, **stranger), (chat, known)
    assert not await _asks(FRIENDS, source="social_item", **stranger)
    assert await _asks(FRIENDS, origin=F, **stranger)


@pytest.mark.parametrize("live", [
    LiveRoom(frozenset(), unnamed=1), LiveRoom(frozenset(), available=False), None,
    LiveRoom(frozenset({ANNA}))], ids=["not named", "unread", "not asked", "named"])
async def test_a_private_chat_is_its_holders_whatever_its_platforms_list_says(live) -> None:
    assert await _asks(ANNA, live=live or UNASKED, origin=G)
    assert await _asks(ANNA, live=live or UNASKED, origin=A)


async def test_a_stranger_in_a_private_chat_closes_what_was_said_elsewhere() -> None:
    for live in (LiveRoom(frozenset({ANNA}), unnamed=1), LiveRoom(frozenset(), unnamed=2)):
        assert await _asks(ANNA, live=live, origin=A)
        assert not await _asks(ANNA, live=live, origin=G)


async def test_somebody_in_no_room_still_sees_where_they_were_themselves() -> None:
    raw = Lineage.of({ROW: [LineageEntry("presence", DORA)]})
    assert await _asks(DORA, lineage=raw)
    assert not await _asks(DORA, lineage=Lineage.of({ROW: [LineageEntry("presence", ANNA)]}))


async def test_a_web_chat_kept_under_a_former_id_is_still_its_holders() -> None:
    before = {"origin": f"{PORTAL}:{BEFORE}"}
    assert await _open_to(**before) == ANNAS_OWN


async def test_a_suspended_persons_private_chat_is_still_nobody_elses() -> None:
    said = {"origin": f"{PORTAL}:{CARL}"}
    for reader in (FRIENDS, GAMES, ANNA):
        for known in (said, {**said, "source": "entity", "pointer": True}):
            assert not await _asks(reader, suspended={CARL}, **known), reader
    assert await _asks(CARL, suspended={CARL}, **said)
    for known in ({"origin": F}, {"source": "social_item"}, {"lineage": _whereabouts(CARL)},
                  {"origin": F, "source": "entity", "pointer": True}):
        assert not await _asks(CARL, suspended={CARL}, **known), "they may not use it now"


@pytest.mark.parametrize("gone", [
    "signal:left-the-unit", f"signal:{ELSEWHERE}", "signal:+85200000000", "telegram:12345678",
    f"{PORTAL}:nobody-now", "unplaced"])
async def test_a_place_that_is_no_group_of_the_unit_is_closed_even_to_a_name(gone) -> None:
    for known in ({}, {"source": "entity", "pointer": True}, {"lineage": _from(gone)}):
        assert await _open_to(origin=gone, **known) == set()


async def test_a_private_chat_that_is_listed_as_a_room_is_no_group() -> None:
    """The policy refuses one; what comes by another way is closed all the same."""
    for address in ("a0000000-0000-4000-8000-000000000001", "+85200000001"):
        listed = {"people": {**PEOPLE, address: {ANNA, BEN, CARL}}, "origin": f"signal:{address}"}
        assert await _open_to(**listed) == set()
        assert await _open_to(**listed, source="entity", pointer=True) == set()


async def test_a_web_chat_that_the_member_read_gives_to_nobody_opens_nothing_else(
        monkeypatch) -> None:
    read_room = LineagePolicy.read_room

    async def to_nobody(self, **asked):
        target = await read_room(self, **asked)
        return replace(target, room=replace(target.room, persons=frozenset()))

    monkeypatch.setattr(LineagePolicy, "read_room", to_nobody)
    assert await _asks(ANNA, origin=A)
    assert not await _asks(ANNA, origin=F)


async def test_a_web_chat_opened_by_a_former_id_is_its_holders() -> None:
    for live in (LiveRoom(frozenset({ANNA})), UNASKED):
        for known in ({"origin": G}, {"origin": A},
                      {"lineage": _whereabouts(ANNA)}, {"source": "social_item"}):
            assert await _asks(BEFORE, live=live, **known), known


async def test_nobody_present_reads_the_shared_rooms_and_no_private_chat() -> None:
    target, scope, _ = await _access().authority(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), frozenset(), None)
    for known in ({"lineage": _from(F, G)}, {"origin": F, "lineage": Lineage.of({
            ROW: [unresolved(F)]})}, {"source": "social_item"}, {"source": "nora_act"}):
        assert _shown(target, scope, **known)
    for known in (_said(A, dm=True), {"origin": A}, {"lineage": _from(F, A)},
                  {"origin": f"signal:{ELSEWHERE}"}, {"source": "messages"},
                  {"origin": F, "lineage": Lineage.of({ROW: [unresolved(None)]})},
                  {"lineage": Lineage.of({ROW: [unresolved(None)]})}):
        assert not _shown(target, scope, **known)


def test_the_people_of_a_unit_are_whom_its_own_groups_name() -> None:
    def room(platform: str, unit: str, person: str) -> RoomFacts:
        return RoomFacts(platform, frozenset({person}), unit, frozenset({person}))

    rooms = (room("signal", UNIT, ANNA), room("signal", "other", BEN), room(PORTAL, UNIT, CARL),
             RoomFacts("signal", frozenset({"anybody"}), UNIT, None))
    assert people_of(RenderRoom(None, rooms=rooms), UNIT) == {ANNA}


@pytest.mark.parametrize(("known", "leaves"), [
    (_said(F), True), (_said(G), True),
    ({"lineage": _from(F, G)}, True),
    (_said(A, dm=True), False),
    ({"origin": F, "lineage": _from(F, A)}, False),
    ({"origin": F, "lineage": Lineage.of({ROW: [unresolved(A)]})}, False),
    ({"origin": F, "lineage": Lineage.of({ROW: [unresolved(None)]})}, False),
    ({"origin": A, "source": "nora_act_outcome"}, False),
    ({"lineage": _whereabouts(ANNA)}, False),
    ({"origin": F, "lineage": _whereabouts(ANNA)}, False),
    ({"lineage": _played(ANNA)}, False),
    ({"source": "presence_stays", "lineage": _whereabouts(BEN)}, False),
], ids=["friends", "games", "both", "own chat", "partly from own chat", "in own chat, unplaced",
        "from nobody knows where", "a deed in own chat", "own whereabouts",
        "own whereabouts, said in friends", "own play", "whereabouts of one who shares"])
async def test_of_what_a_page_shows_only_words_of_shared_rooms_leave_for_an_mcp_client(
    known, leaves,
) -> None:
    asked = _access(on={FRIENDS, GAMES}, circles=SHARING)
    _, page = await Readers(asked.access, asked._lineage).clearance_of(ANNA, UNIT)
    said = {"origin": None, "source": "claim", **known}
    lineage = said.pop("lineage", None)
    raw = lineage.to_json() if isinstance(lineage, Lineage) else lineage or {}
    if said["origin"] or lineage is not None:
        assert page.for_outside().permits(raw, **said) is leaves
    assert page.permits(raw, **said) or _nowhere(lineage), "the person reads it"
    # Of another private chat than the one it is asked for, too.
    assert not page.for_outside(frozenset({F, A})).permits(
        _from(F).to_json(), origin=F, source="claim")


def _nowhere(lineage: Any) -> bool:
    return isinstance(lineage, Lineage) and lineage == Lineage.of({ROW: [unresolved(None)]})
