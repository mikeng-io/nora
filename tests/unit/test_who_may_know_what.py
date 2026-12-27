"""Every row of the example in `docs/design/principles.md`, asked of the one check, and what its
section «One check» names, over the shapes in which records are stored. Placeholders throughout."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nora.domain.disclosure import Audience, Sources, audience, nobody_present, sources
from nora.domain.graph_registration import source_lineage
from nora.domain.lineage import (
    ROW,
    Lineage,
    LiveRoom,
    RenderRoom,
    RoomFacts,
    message,
    own_room_lineage,
)

ANNA, BEN, CARL = "anna", "ben", "carl"
UNIT = "unit"


def _room(platform: str, name: str, *people: str, unit: str = UNIT) -> RoomFacts:
    return RoomFacts(platform, frozenset({name}), unit, frozenset(people), primary_id=name)


FRIENDS = _room("signal", "friends", ANNA, BEN, CARL)
GAMES = _room("discord", "games", ANNA, BEN)
ANNAS, CARLS = _room("signal", "anna-dm", ANNA), _room("signal", "carl-dm", CARL)
#: A policy's rooms never hold it, so whoever builds an audience hands it over.
ANNAS_WEB = _room("portal", ANNA, ANNA)
ELSEWHERE = _room("signal", "elsewhere", ANNA, BEN, unit="other")
ROOMS = (FRIENDS, GAMES, ANNAS, CARLS, ELSEWHERE)
DIRECT = ANNAS.references | CARLS.references | ANNAS_WEB.references
F, G, A, WEB = "signal:friends", "discord:games", "signal:anna-dm", f"portal:{ANNA}"


def _in(
    room: RoomFacts, *more: RoomFacts, aliases: dict[str, str] | None = None, **seen: Any
) -> Audience:
    live = LiveRoom(**{"person_ids": room.persons or frozenset({ANNA}), **seen})
    return audience(
        RenderRoom(room, (*ROOMS, *more), live=live, aliases=aliases or {}),
        direct=DIRECT,
        own=(ANNAS, ANNAS_WEB) if room in (ANNAS, ANNAS_WEB) else (),
    )


def _from(*rooms: str) -> Any:
    return Lineage.of({ROW: [message(room) for room in rooms]}).to_json()


def _said(room: str, *, dm: bool = False) -> Sources:
    """Words said in `room`, as the graph stores them."""
    stored = source_lineage("messages", origin=room, lineage=Lineage(), unit_pass=False, is_dm=dm)
    return sources(room, stored.to_json())


def _open_to(record: Sources) -> list[str]:
    asked = {"friends": FRIENDS, "games": GAMES, "anna": ANNAS, "carl": CARLS}
    return [name for name, room in asked.items() if _in(room).may_know(record)]


ALL = ["friends", "games", "anna", "carl"]
TABLE = {
    "Friends": (_said(F), ALL),
    "Games": (_said(G), ["games", "anna"]),
    "Anna's private chat": (_said(A, dm=True), ["anna"]),
    "a conclusion from Friends and Games": (sources(None, _from(F, G)), ["games", "anna"]),
    "a job she did in Games": (sources(G, {}), ["games", "anna"]),
    "how people talk in Games": (sources(G, _from(G)), ["games", "anna"]),
    "a document of Games shared with the unit": (Sources.given(UNIT), ALL),
    "a place saved for the unit": (sources(None, {}, given_to=UNIT), ALL),
}


@pytest.mark.parametrize("known", TABLE)
def test_the_example_of_the_principles_holds(known) -> None:
    record, rooms = TABLE[known]
    assert _open_to(record) == rooms


def test_all_private_chats_of_one_identity_are_open_to_it_alone() -> None:
    for said in (
        _said(A, dm=True),
        sources(A, {}),
        sources(WEB, {}),
        _said(A, dm=True) | _said(WEB, dm=True),
    ):
        assert _in(ANNAS_WEB).may_know(said) and _in(ANNAS).may_know(said)
        assert _open_to(said) == ["anna"]
    alone = _room("signal", "alone", ANNA)
    assert not _in(alone, alone).may_know(sources(A, {})), "a group stays a group, however small"


def test_a_private_chat_with_somebody_else_in_it_is_closed_to_the_others() -> None:
    joined = _in(ANNAS, person_ids=frozenset({ANNA, BEN}))
    assert joined.may_know(sources(A, {}))
    assert not joined.may_know(sources(WEB, {})) and not joined.may_know(sources(G, {}))


@pytest.mark.parametrize(
    "raw",
    [
        _from(F),
        [["perception", None, G, [["message", None, F]]]],
        [["perception", None, None, [["message", None, F]]]],
    ],
)
def test_the_room_a_record_was_written_in_always_counts(raw) -> None:
    assert _open_to(sources(G, raw)) == ["games", "anna"]
    assert _open_to(sources(A, raw)) == (["anna"])


def test_a_room_named_by_what_was_read_or_by_who_read_it_counts() -> None:
    for raw in (
        [["perception", None, G, [["message", None, F]]]],
        [["perception", None, F, [["message", None, G]]]],
    ):
        assert _open_to(sources(None, raw)) == ["games", "anna"]


@pytest.mark.parametrize(
    "entry",
    [
        ["message", None, None],
        ["unresolved", None, None],
        ["something new", None, None],
        ["perception", None, None],
        ["social", None, None],
        ["message", None, None, [["message", None, F]]],
        ["message"],
        "x",
    ],
)
def test_a_source_that_cannot_be_placed_closes_the_record_or_keeps_it_in_its_room(entry) -> None:
    raw = [["message", None, F], entry]
    assert _open_to(sources(None, raw)) == []
    assert _open_to(sources(None, raw, given_to=UNIT)) == []
    assert _open_to(sources(F, raw)) == ["friends"]


@pytest.mark.parametrize(
    "raw", ["garbage", '[["message",null,"signal:anna-dm"]]', 5, True, {"row": []}, {"row": "x"}]
)
def test_what_cannot_be_read_keeps_the_record_in_its_room(raw) -> None:
    assert _open_to(sources(F, raw)) == ["friends"]
    assert _open_to(sources(None, raw)) == []


def test_a_kind_nobody_wrote_a_rule_for_stays_in_the_room_it_names() -> None:
    assert _open_to(sources(None, [["something new", None, F]])) == ["friends"]


def test_what_was_folded_for_one_room_stays_there() -> None:
    folded = sources(F, own_room_lineage(F, ["body"]).to_json())
    assert _open_to(folded) == ["friends"]


def test_nothing_crosses_units() -> None:
    there = _in(ELSEWHERE)
    assert there.may_know(sources("signal:elsewhere", {})) and there.may_know(
        Sources.given("other")
    )
    assert not there.may_know(sources(F, {})) and not there.may_know(Sources.given(UNIT))
    assert _open_to(sources("signal:elsewhere", {})) == _open_to(Sources.given("other")) == []
    assert _open_to(Sources.given(UNIT) | Sources.given("other")) == []
    thinking = nobody_present(ROOMS, "other", direct=DIRECT, aliases={})
    assert not thinking.may_know(Sources.given(UNIT)) and not thinking.may_know(sources(F, {}))


@pytest.mark.parametrize(
    "seen",
    [
        {"unnamed": 1},
        {"available": False},
        {"degraded": True},
        {"person_ids": frozenset()},
    ],
)
def test_with_somebody_unknown_only_the_room_itself_is_open(seen) -> None:
    here = _in(GAMES, **seen)
    assert here.may_know(sources(G, {}))
    assert not here.may_know(sources(F, {})) and not here.may_know(Sources.given(UNIT))


def test_everybody_counts_whom_the_room_names_or_who_was_seen_in_it() -> None:
    assert not _in(FRIENDS, person_ids=frozenset({ANNA, BEN})).may_know(sources(G, {}))
    joined = _in(GAMES, person_ids=frozenset({ANNA, BEN, "dora"}))
    assert not joined.may_know(sources(F, {}))
    assert not joined.may_know(Sources.given(UNIT)), "dora is known and in no room of the unit"
    assert not _in(
        GAMES,
        _room("signal", "theirs", "dora", unit="other"),
        person_ids=frozenset({ANNA, BEN, "dora"}),
    ).may_know(Sources.given(UNIT))


def test_somebody_under_a_former_id_is_the_same_person() -> None:
    former = replace(GAMES, persons=frozenset({"anna-before", BEN}))
    here = _in(former, aliases={"anna-before": ANNA})
    assert here.may_know(sources(F, {})) and here.may_know(Sources.given(UNIT))


def test_a_room_that_names_somebody_by_a_former_id_is_still_theirs() -> None:
    former = replace(GAMES, ids=frozenset({"before"}), persons=frozenset({"anna-before", BEN}))
    here = _in(GAMES, former, aliases={"anna-before": ANNA})
    assert here.may_know(sources("discord:before", {}))


def test_a_private_chat_that_names_somebody_else_too_is_nobodys_own() -> None:
    joined = replace(ANNAS_WEB, persons=frozenset({ANNA, BEN}))
    here = audience(
        RenderRoom(ANNAS, ROOMS, live=LiveRoom(person_ids=frozenset({ANNA}))),
        direct=DIRECT,
        own=(joined,),
    )
    assert here.may_know(sources(A, {})) and not here.may_know(sources(WEB, {}))


def test_a_private_chat_read_twice_is_one_room_under_all_its_ids() -> None:
    before = replace(ANNAS_WEB, ids=frozenset({ANNA, "anna-before"}))
    here = audience(
        RenderRoom(ANNAS_WEB, ROOMS, live=LiveRoom(person_ids=frozenset({ANNA}))),
        direct=DIRECT,
        own=(ANNAS, before),
    )
    for room in (WEB, "portal:anna-before", A):
        assert here.may_know(sources(room, {}))


def test_the_room_itself_goes_by_every_id_it_has() -> None:
    before = replace(GAMES, ids=frozenset({"games", "games-before"}))
    here = audience(
        RenderRoom(
            GAMES, (before,), live=LiveRoom(person_ids=GAMES.persons or frozenset(), unnamed=1)
        ),
        direct=DIRECT,
    )
    assert here.may_know(sources("discord:games-before", {}))


def test_a_private_chat_handed_over_is_private_without_being_named_so() -> None:
    alone = _room("signal", "alone", ANNA)
    here = audience(
        RenderRoom(alone, ROOMS, live=LiveRoom(person_ids=frozenset({ANNA}))),
        direct=frozenset(),
        own=(ANNAS_WEB,),
    )
    assert not here.may_know(sources(WEB, {}))


def test_a_limit_is_asked_about_the_id_in_use() -> None:
    post = sources(None, [["social", "carl-before", None]], given_to=UNIT)
    refusing = _in(FRIENDS, aliases={"carl-before": CARL})
    assert not refusing.may_know(post, allowed=lambda _, who: who != CARL)
    assert refusing.may_know(post, allowed=lambda _, who: who == CARL)
    thinking = nobody_present(ROOMS, UNIT, direct=DIRECT, aliases={"carl-before": CARL})
    assert not thinking.may_know(post, allowed=lambda _, who: who != CARL)


def test_a_limit_about_somebody_needs_the_rule_that_decides_on_it() -> None:
    post = sources(None, [["social", CARL, None]], given_to=UNIT)
    assert _open_to(post) == []
    asked = []
    assert _in(FRIENDS).may_know(post, allowed=lambda *about: not asked.append(about))
    assert asked == [("social", CARL)]
    assert not _in(FRIENDS).may_know(
        sources(None, [["social", CARL, None]]), allowed=lambda *_: True
    ), "given to nobody, so not known"


def test_nobody_present_reads_the_rooms_of_one_unit_and_no_private_chat() -> None:
    thinking = nobody_present(ROOMS, UNIT, direct=DIRECT, aliases={})
    for record in (
        sources(None, _from(F, G)),
        Sources.given(UNIT),
        sources(F, own_room_lineage(F, ["body"]).to_json()),
    ):
        assert thinking.may_know(record)
    assert not thinking.may_know(sources(None, _from(F, A)))
    assert not thinking.may_know(_said(A, dm=True))


@pytest.mark.parametrize(
    "twin",
    [replace(FRIENDS, platform="discord"), replace(FRIENDS, platform="discord", unit="other")],
)
def test_a_reference_that_names_two_rooms_names_neither(twin) -> None:
    for room in (GAMES, FRIENDS):
        here = _in(room, twin)
        assert here.may_know(sources(F, {})) and not here.may_know(sources("friends", {}))


def test_an_id_that_is_somebodys_own_names_no_room_of_theirs() -> None:
    assert not _in(ANNAS_WEB).may_know(sources(ANNA, {}))


def test_what_comes_from_a_room_without_named_people_stays_in_it() -> None:
    lobby = replace(FRIENDS, ids=frozenset({"lobby"}), persons=None)
    here = _in(lobby, lobby)
    assert here.may_know(sources("signal:lobby", {})) and not here.may_know(sources(F, {}))
    assert not _in(GAMES, lobby).may_know(sources("signal:lobby", {}))


def test_nothing_is_open_where_there_is_no_room() -> None:
    nowhere = audience(RenderRoom(None, ROOMS), direct=DIRECT)
    assert not any(nowhere.may_know(record) for record, _ in TABLE.values())
    assert not _in(FRIENDS).may_know(Sources())
    assert not (sources(F, {}) | Sources()).known
