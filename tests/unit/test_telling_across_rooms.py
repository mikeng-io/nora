"""A unit may have what is said in its group rooms open to all of it. What stays closed even so,
beside the same words that are open. The people and what they say are invented."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.clearance import Clearance
from nora.domain.lineage import (
    PORTAL,
    ROW,
    Lineage,
    LineageEntry,
    LiveRoom,
    document,
    message,
    unresolved,
)
from nora.domain.models import PersonRef
from nora.memory.domain.retrieval import RetrievalScope
from nora.people.app.registry_from_file import rows_from_policy
from nora.people.app.registry_policy import policy_from_rows
from nora.persons import Persons
from nora.policy import Conversation, Policy, load_policy

ANNA, BEN, CARL, DORA = "anna", "ben", "carl", "dora"
UNIT, OTHER = "unit", "other"
OFFICE, DESK, AWAY = "office", "desk", "away"
#: Carl is not at the desk. Dora is in another unit alone.
PEOPLE = {OFFICE: {ANNA, BEN, CARL}, DESK: {ANNA, BEN}, AWAY: {ANNA, BEN, CARL, DORA}}
HERE, D, W, A = f"signal:{OFFICE}", f"signal:{DESK}", f"signal:{AWAY}", f"{PORTAL}:{ANNA}"
EVERYBODY = LiveRoom(frozenset({ANNA, BEN, CARL}))
SAID = {"origin": D, "source": "messages"}


def _from(*entries: LineageEntry) -> list[Any]:
    return Lineage.of({ROW: entries}).to_json()


AGREED = {"origin": D, "lineage": _from(message(D))}
#: A plan for the office made from what was agreed at the desk.
PLAN = {"origin": HERE, "lineage": _from(message(HERE), message(D)), "source": "intention"}


def _readers(*telling: str, links: tuple[AcquaintanceLink, ...] = (),
             circles: tuple[frozenset[str], ...] = ()) -> Readers:
    rooms = tuple(
        Conversation("signal", frozenset({key}), frozenset(names), primary_id=key,
                     unit=OTHER if key == AWAY else UNIT, location=key == DESK)
        for key, names in PEOPLE.items())
    policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms}, _primary=UNIT,
                    dm_persons=frozenset({ANNA, CARL}), _telling_units=frozenset(telling))
    access = IdentityAccess.for_files(
        Persons({who: PersonRef(who, who.title()) for who in (ANNA, BEN, CARL, DORA)}, {}), policy)

    async def read(unit: str) -> tuple[AcquaintanceLink, ...]:
        return links if unit == UNIT else ()

    access.acquaintance_links = read
    lineage = LineagePolicy.from_policy(policy, access=access)
    return Readers(access, replace(lineage, circles=circles))


async def _in(
    key: str, live: LiveRoom | None = EVERYBODY, *telling: str, **world: Any,
) -> Clearance:
    platform = PORTAL if key in (ANNA, CARL) else "signal"
    _, given = await _readers(*(telling or (UNIT,)), **world).clearance_for(platform, key, live)
    return given


def _open(given: Clearance, *, origin: str | None = None, lineage: Any = None,
          source: str = "claim", record: str | None = None) -> bool:
    return given.permits(lineage, origin=origin, source=source, record=record)


@pytest.mark.parametrize("known", [
    SAID, AGREED, PLAN, {"origin": D, "lineage": _from(message(D)), "source": "graph_exchange"},
    {"lineage": _from(message(D), message(HERE))}, {"lineage": _from(message(D)), "source": ""},
    {"lineage": _from(message(D), LineageEntry("social", BEN))},
], ids=["a line", "a note", "a plan for the office", "a talk", "a note from both rooms",
        "a message on its way", "a note that a post is in too"])
async def test_a_colleague_who_was_not_there_may_be_told_only_where_the_unit_is_set_so(known):
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        assert _open(await _in(key, live), **known), key
        # Off, and so is any unit that does not say it.
        assert not _open(await _in(key, live, OTHER), **known), key


@pytest.mark.parametrize("live", [
    LiveRoom(frozenset({ANNA, BEN, CARL, DORA})), LiveRoom(EVERYBODY.person_ids, unnamed=1),
    LiveRoom(frozenset(), available=False), LiveRoom(EVERYBODY.person_ids, degraded=True), None,
], ids=["somebody of no room of the unit", "an unknown account", "a list that was not read",
        "a list read in part", "nobody looked"])
async def test_a_guest_closes_it_in_that_room(live):
    given = await _in(OFFICE, live)
    assert not given.told
    assert not any(_open(given, **known) for known in (SAID, AGREED, PLAN))
    assert _open(given, origin=HERE, source="messages")  # The room's own words stay open.


@pytest.mark.parametrize("known", [
    {"origin": A, "source": "messages"}, {"origin": A, "lineage": _from(message(A))},
    {"origin": A, "lineage": _from(unresolved(A))},
    {"lineage": _from(message(D), message(A))}, {"lineage": _from(message(D), unresolved(A))},
    {"origin": D, "lineage": _from(message(D), unresolved(None))},
], ids=["a line", "a note", "what it is from is not known", "a conclusion from it and the desk",
        "the same, not known", "a source that says no room"])
async def test_a_private_chat_stays_sealed_with_what_was_concluded_from_it(known):
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        assert not _open(await _in(key, live), **known), key


async def test_nothing_crosses_units():
    known = {"origin": W, "lineage": _from(message(W))}
    away = await _in(AWAY, LiveRoom(frozenset(PEOPLE[AWAY])), UNIT, OTHER)
    assert _open(away, **known) and not _open(away, **AGREED)
    assert not _open(await _in(OFFICE, EVERYBODY, UNIT, OTHER), **known)


@pytest.mark.parametrize("known", [
    {"origin": D, "lineage": _from(message(D), LineageEntry("presence", BEN))},
    {"lineage": _from(LineageEntry("presence", BEN), message(D))},
    {"origin": D, "lineage": _from(LineageEntry("presence", BEN, D))},
    {"origin": D, "lineage": _from(LineageEntry("presence", BEN)), "source": "presence_event"},
    {"origin": D, "lineage": _from(LineageEntry("play", None, D))},
    {"origin": D, "lineage": _from(LineageEntry("play", BEN, D))},
    {"origin": D, "lineage": _from(LineageEntry("face", BEN, D))},
], ids=["a note with a place", "one of no room", "the place itself", "an arrival", "nobody's play",
        "play seen there", "a face seen there"])
async def test_where_people_are_and_what_they_play_keep_their_own_rules(known):
    sharing = (frozenset({ANNA, BEN}),)  # Location is on at the desk alone.
    assert not _open(await _in(OFFICE, circles=sharing), **known)
    assert not _open(await _in(OFFICE, EVERYBODY, OTHER, circles=sharing), **known)
    if known["lineage"][0][1] is not None:
        desk = await _in(DESK, LiveRoom(frozenset(PEOPLE[DESK])), circles=sharing)
        assert _open(desk, **known)


async def test_what_was_held_of_somebody_before_they_joined_stays_closed_to_them():
    links = (AcquaintanceLink("entity:known", frozenset({CARL}), records=frozenset({"line"})),)
    of_them = {"origin": D, "lineage": _from(
        message(D), LineageEntry("acquaintance", "entity:known"))}
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        given = await _in(key, live, links=links)
        assert not _open(given, **of_them) and not _open(given, **SAID, record="line")
        assert _open(given, **SAID, record="another line")


@pytest.mark.parametrize("source", [
    "document_revision", "media_objects", "media_item", "compute_jobs", "browser_tasks",
    "computer_exports", "nora_act_outcome", "platform_observation", "platform_object_state",
])
async def test_a_document_a_file_and_a_job_stay_with_their_room(source):
    given = await _in(OFFICE)
    for lineage in (None, _from(message(D))):
        assert not _open(given, origin=D, lineage=lineage, source=source)
    # One of this room may be made from what may be told here, or its own people could not read it.
    assert _open(given, origin=HERE, lineage=_from(message(HERE), message(D)), source=source)


async def test_what_was_made_with_a_document_in_view_stays_with_its_room_too():
    read = _from(message(D), document(D))
    given = await _in(OFFICE)
    for known in ({"lineage": read, "source": ""}, {"origin": HERE, "lineage": read}):
        assert not _open(given, **known)
        assert _open(await _in(DESK, LiveRoom(frozenset(PEOPLE[DESK]))), **{**known, "origin": D})
    assert _open(given, origin=HERE, lineage=_from(message(HERE), document(HERE)))


async def test_nobody_can_look_at_more_than_before():
    """Rooms are listed, and transcripts, files, jobs and pages searched, within `rooms`."""
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        on, off = await _in(key, live), await _in(key, live, OTHER)
        assert on.told == {OFFICE, DESK, HERE, D}
        assert replace(on, told=frozenset()) == off == on.looking()
        assert D not in on.rooms
    _, page = await _readers(UNIT).clearance_of(CARL, UNIT)
    _, before = await _readers(OTHER).clearance_of(CARL, UNIT)
    assert page == before and not any(_open(page, **known) for known in (SAID, AGREED, PLAN))


async def test_a_search_for_whoever_is_here_looks_where_it_may_tell_from():
    for telling, there in ((UNIT, True), (OTHER, False)):
        scope = RetrievalScope(UNIT, HERE, False, frozenset(), frozenset(), None, {},
                               clearance=await _in(OFFICE, EVERYBODY, telling))
        assert (D in (scope.search_rooms or ())) is there


def _file(tmp_path: Path, line: str) -> Policy:
    path = tmp_path / "policy.toml"
    path.write_text(f"""
[[conversations]]
platform = "telegram"
id = "-1001000000001"
label = "Desk"
unit = "team"
persons = ["anna"]
[units.team]
{line}
""")
    return load_policy(path)


def test_a_unit_does_not_tell_across_its_rooms_unless_its_table_says_so(tmp_path):
    for line, tells in (("", False), ("tells_across_rooms = false", False),
                        ("tells_across_rooms = true", True)):
        policy = _file(tmp_path, line)
        rows = rows_from_policy(policy, ())
        for held in (policy, policy_from_rows(rows, policy.statements)):
            assert held.tells_across_rooms("team") is tells, line
            [room] = LineagePolicy.from_policy(held).rooms
            assert room.tells_across_rooms is tells
    assert not policy.tells_across_rooms("another")
