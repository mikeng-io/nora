"""Every row of the example in `docs/design/principles.md`, asked of the one check, and the cases
its section «One check» names. Placeholders throughout."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.disclosure import Sources, audience, nobody_present, sources
from nora.domain.lineage import (
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    LiveRoom,
    RenderRoom,
    RoomFacts,
    message,
    unresolved,
)

ANNA, BEN, CARL = "anna", "ben", "carl"
UNIT = "unit"


def _room(platform: str, name: str, *people: str, unit: str = UNIT) -> RoomFacts:
    return RoomFacts(platform, frozenset({name}), unit, frozenset(people), primary_id=name)


FRIENDS = _room("signal", "friends", ANNA, BEN, CARL)
GAMES = _room("discord", "games", ANNA, BEN)
ANNAS, ANNAS_WEB, CARLS = (
    _room("signal", "anna-dm", ANNA), _room("portal", ANNA, ANNA), _room("signal", "carl-dm", CARL))
ELSEWHERE = _room("signal", "elsewhere", ANNA, BEN, unit="other")
ROOMS = (FRIENDS, GAMES, ANNAS, ANNAS_WEB, CARLS, ELSEWHERE)
DIRECT = frozenset({"signal:anna-dm", "anna-dm", f"portal:{ANNA}", "signal:carl-dm", "carl-dm"})


def _in(room: RoomFacts, **seen):
    live = LiveRoom(**{"person_ids": room.persons, **seen})
    return audience(RenderRoom(room, ROOMS, live=live), direct=DIRECT)


def _from(*rooms: str) -> list:
    return Lineage.of({ROW: [message(room) for room in rooms]}).to_json()


F, G, A = "signal:friends", "discord:games", "signal:anna-dm"
TABLE = {
    "Friends": (sources(F, _from(F)), "yes yes yes yes"),
    "Games": (sources(G, _from(G)), "no yes yes no"),
    "Anna's private chat": (sources(A, _from(A)), "no no yes no"),
    "a conclusion from Friends and Games": (sources(None, _from(F, G)), "no yes yes no"),
    "a job she did in Games": (sources(G, {}), "no yes yes no"),
    "how people talk in Games": (sources(G, _from(G)), "no yes yes no"),
    "a document of Games shared with the unit": (Sources(unit=True), "yes yes yes yes"),
    "a place saved for the unit": (sources(None, {}, given_to_unit=True), "yes yes yes yes"),
}


@pytest.mark.parametrize("known", TABLE)
def test_the_example_of_the_principles_holds(known) -> None:
    record, answers = TABLE[known]
    asked = [_in(room).may_know(record) for room in (FRIENDS, GAMES, ANNAS, CARLS)]
    assert asked == [answer == "yes" for answer in answers.split()]


def test_all_private_chats_of_one_identity_are_open_to_it_alone() -> None:
    said = sources(A, {})
    assert _in(ANNAS_WEB).may_know(said)
    alone = _room("signal", "alone", ANNA)
    with_anna = audience(RenderRoom(alone, (*ROOMS, alone), live=LiveRoom(alone.persons)),
                         direct=DIRECT)
    assert not with_anna.may_know(said), "a group stays a group, however few are in it"


def test_what_came_from_a_private_chat_too_stays_with_its_holder() -> None:
    mixed = sources(None, _from(G, A))
    assert _in(ANNAS).may_know(mixed)
    assert not _in(GAMES).may_know(mixed)


def test_nothing_crosses_units() -> None:
    assert not _in(GAMES).may_know(sources("signal:elsewhere", {}))


@pytest.mark.parametrize("seen", [
    {"unnamed": 1}, {"available": False}, {"degraded": True}, {"person_ids": frozenset()},
])
def test_with_somebody_unknown_only_the_room_itself_is_open(seen) -> None:
    here = _in(GAMES, **seen)
    assert here.may_know(sources(G, {}))
    assert not here.may_know(sources(F, {})) and not here.may_know(Sources(unit=True))


def test_somebody_seen_whom_the_room_does_not_name_counts() -> None:
    assert _in(GAMES).may_know(sources(F, {}))
    joined = _in(GAMES, person_ids=frozenset({ANNA, BEN, "dora"}))
    assert not joined.may_know(sources(F, {}))
    assert not joined.may_know(Sources(unit=True)), "dora is known and in no room of the unit"


def test_somebody_the_room_names_counts_though_not_seen_yet() -> None:
    here = _in(FRIENDS, person_ids=frozenset({ANNA, BEN}))
    assert not here.may_know(sources(G, {}))


def test_one_source_that_cannot_be_placed_closes_the_whole_record() -> None:
    half = Lineage.of({ROW: [message(F), unresolved(None)]}).to_json()
    assert not _in(FRIENDS).may_know(sources(None, half))


def test_unknown_means_closed() -> None:
    assert not _in(FRIENDS).may_know(sources(None, {}))
    assert not _in(FRIENDS).may_know(Sources())
    lost = sources(F, Lineage.of({ROW: [unresolved(F)]}).to_json())
    assert _in(FRIENDS).may_know(lost)
    assert not _in(GAMES).may_know(lost), "what it was made from is not known, so it stays"
    assert not (sources(F, {}) | Sources()).known


def test_a_malformed_statement_keeps_the_record_in_its_room() -> None:
    for raw in ([["message"]], {"row": "x"}, {"row": []}):
        assert _in(FRIENDS).may_know(sources(F, raw))
        assert not _in(GAMES).may_know(sources(F, raw))
        assert not _in(FRIENDS).may_know(sources(None, raw))


def test_what_is_read_through_a_picture_counts_as_a_source() -> None:
    read = LineageEntry("perception", reads=(message(G),))
    assert not _in(FRIENDS).may_know(sources(None, Lineage.of({ROW: [read]}).to_json()))


def test_a_limit_about_somebody_is_no_source() -> None:
    """A post names its author; that it was given to the unit is what its writer says."""
    post = Lineage.of({ROW: [LineageEntry(SOCIAL, CARL)]}).to_json()
    assert not _in(FRIENDS).may_know(sources(None, post))
    assert _in(FRIENDS).may_know(sources(None, post, given_to_unit=True))


def test_nobody_present_reads_the_rooms_of_one_unit_and_no_private_chat() -> None:
    thinking = nobody_present(ROOMS, UNIT, direct=DIRECT)
    assert thinking.may_know(sources(None, _from(F, G)))
    assert not thinking.may_know(sources(None, _from(F, A)))
    assert not thinking.may_know(sources("signal:elsewhere", {}))


def test_a_reference_that_names_two_rooms_names_neither() -> None:
    twin = replace(FRIENDS, platform="discord")
    here = audience(RenderRoom(GAMES, (*ROOMS, twin), live=LiveRoom(GAMES.persons)), direct=DIRECT)
    assert here.may_know(sources(F, {})) and not here.may_know(sources("friends", {}))


def test_an_open_room_is_known_to_nobody_by_name() -> None:
    lobby = replace(FRIENDS, ids=frozenset({"lobby"}), persons=None)
    here = audience(RenderRoom(lobby, (*ROOMS, lobby), live=LiveRoom(frozenset({ANNA}))),
                    direct=DIRECT)
    assert here.may_know(sources("signal:lobby", {})) and not here.may_know(sources(F, {}))
