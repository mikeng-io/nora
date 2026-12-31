"""A unit may have what is said in its group rooms open to all of it. What stays closed even so,
beside the same words that are open. The people and what they say are invented."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.clearance import Clearance
from nora.domain.graph_registration import MAY_BE_WORDS, source_lineage
from nora.domain.lineage import (
    ACQUAINTANCE,
    KINDS,
    PORTAL,
    ROW,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    LiveRoom,
    message,
    said,
    unresolved,
)
from nora.domain.media import MediaBlob, MediaRef
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.infra.sql.record_insert import record_insert_values, typed
from nora.infra.sql.schema import METADATA
from nora.memory import gathering, looked_into, note_looked_up
from nora.memory.app.pass_sources import looked_up
from nora.memory.domain.admission_proposals import RowFacts
from nora.memory.domain.asked_change import keeps_scope
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.memory.domain.retrieval import RetrievalScope
from nora.people.app.registry_from_file import rows_from_policy
from nora.people.app.registry_policy import policy_from_rows
from nora.persons import Persons
from nora.platform.bridge.rehydrate import message_from_dict, message_to_dict
from nora.policy import Conversation, Policy, load_policy

ANNA, BEN, CARL, DORA = "anna", "ben", "carl", "dora"
UNIT, OTHER = "unit", "other"
OFFICE, DESK, AWAY = "office", "desk", "away"
#: Carl is not at the desk. Dora is in another unit alone.
PEOPLE = {OFFICE: {ANNA, BEN, CARL}, DESK: {ANNA, BEN}, AWAY: {ANNA, BEN, CARL, DORA}}
HERE, D, W, A = f"signal:{OFFICE}", f"signal:{DESK}", f"signal:{AWAY}", f"{PORTAL}:{ANNA}"
EVERYBODY = LiveRoom(frozenset({ANNA, BEN, CARL}))


def _from(*entries: LineageEntry) -> list[Any]:
    return Lineage.of({ROW: entries}).to_json()


SAID = {"origin": D, "lineage": _from(said(D)), "source": "messages"}
AGREED = {"origin": D, "lineage": _from(said(D))}
#: A plan for the office made from what was agreed at the desk.
PLAN = {"origin": HERE, "lineage": _from(said(HERE), said(D)), "source": "intention"}


def _readers(*telling: str, guest_at: str = "", links: tuple[AcquaintanceLink, ...] = (),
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
    return Readers(access, replace(lineage, circles=circles, rooms=tuple(
        replace(r, persons=None, present=r.persons, unnamed=True)
        if r.primary_id == guest_at else r for r in lineage.rooms)))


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
    SAID, AGREED, PLAN, {"origin": D, "lineage": _from(said(D)), "source": "graph_exchange"},
    {"lineage": _from(said(D), said(HERE))}, {"lineage": _from(said(D)), "source": ""},
], ids=["a line", "a note", "a plan for the office", "a talk", "a note from both rooms",
        "a message on its way"])
async def test_a_colleague_who_was_not_there_may_be_told_only_where_the_unit_is_set_so(known):
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        assert _open(await _in(key, live), **known), key
        assert not _open(await _in(key, live, UNIT), **{
            **known, "lineage": [*(known.get("lineage") or ()), message(D).to_json()],
            "source": "claim"}), key  # With a source beside it that is not known to be words.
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


async def test_what_is_of_this_very_room_may_stand_beside_what_is_told_there():
    given = await _in(OFFICE)
    assert _open(given, origin=HERE, lineage=_from(message(HERE), said(D)))
    assert not _open(given, origin=HERE, lineage=_from(message(HERE), message(D)))


def test_beside_what_is_not_known_to_be_words_nothing_of_a_room_is_known_to_be():
    assert Lineage.of({ROW: [said(D), said(HERE), message(D)]}) == Lineage.of(
        {ROW: [message(D), said(HERE)]})


async def test_a_guest_in_the_room_it_came_from_closes_nothing_elsewhere():
    """A customer in a project room is no reason to keep from a colleague what was agreed there."""
    given = await _in(OFFICE, guest_at=DESK)
    assert all(_open(given, **known) for known in (SAID, AGREED, PLAN))
    assert not (await _in(DESK, LiveRoom(frozenset(PEOPLE[DESK]), unnamed=1), guest_at=DESK)).told


@pytest.mark.parametrize("known", [
    {"origin": A, "lineage": _from(said(A)), "source": "messages"},
    {"origin": A, "lineage": _from(message(A))},
    {"origin": A, "lineage": _from(unresolved(A))},
    {"lineage": _from(said(D), said(A))}, {"lineage": _from(said(D), unresolved(A))},
    {"origin": D, "lineage": _from(said(D), unresolved(None))}, {**AGREED, "origin": A},
], ids=["a line", "a note", "what it is from is not known", "a conclusion from it and the desk",
        "the same, not known", "a source that says no room",
        "a note kept there from the desk alone"])
async def test_a_private_chat_stays_sealed_with_what_was_concluded_from_it(known):
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        assert not _open(await _in(key, live), **known), key


async def test_nothing_crosses_units():
    known = {"origin": W, "lineage": _from(said(W))}
    away = await _in(AWAY, LiveRoom(frozenset(PEOPLE[AWAY])), UNIT, OTHER)
    assert _open(away, **known) and not _open(away, **AGREED)
    assert not _open(await _in(OFFICE, EVERYBODY, UNIT, OTHER), **known)


def _sources() -> list[str]:
    """Every table there is, and whatever else a caller of Clearance names as its source."""
    named = {name for path in Path("nora").rglob("*.py")
             for name in re.findall(r'"?source"?(?:=|: )"([a-z_]+)"', path.read_text())}
    return sorted({*METADATA.tables, *ITEM_SOURCES, *AGGREGATE_FAMILIES, *named})


async def test_only_words_are_told_so_that_a_new_kind_of_source_starts_closed():
    given, sources = await _in(OFFICE), _sources()
    assert {"document_revision", "media_item", "compute_jobs", "message_reaction"} <= set(sources)
    # No source is words by its name alone: a line may be Nora's, or carry a picture.
    assert not [source for source in sources if _open(given, origin=D, source=source)]
    made = {source for source in sources if _open(given, **AGREED, source=source)}
    assert made == MAY_BE_WORDS - {""}  # A document or a file made of words is none itself.
    for source in sources:  # What Nora writes from it, also where that was made from words itself.
        for lineage in (Lineage(), Lineage.of({ROW: [message(D)]}), Lineage.of({ROW: [said(D)]})):
            drawn = source_lineage(source, origin=D, lineage=lineage, unit_pass=True)
            told = _open(given, origin=D, lineage=drawn.to_json())
            assert told is (
                source in MAY_BE_WORDS and lineage == Lineage.of({ROW: [said(D)]})), source


@pytest.mark.parametrize("kind", sorted(KINDS | {UNRESOLVED, "a kind nobody has written"}))
async def test_a_source_of_any_other_kind_closes_what_words_are_in_too(kind):
    sharing = (frozenset({ANNA, BEN, CARL}),)
    for entry in (LineageEntry(kind, who, room) for who in (None, BEN)
                  for room in (None, D, HERE) if (kind, room) != ("message", HERE)):
        given = await _in(OFFICE, circles=sharing)
        for known in ({"origin": D, "lineage": _from(entry)}, {"lineage": _from(entry, said(D))}):
            assert not _open(given, **known) or kind == ACQUAINTANCE, (entry, known)


async def test_that_something_is_words_changes_no_other_answer():
    """Without the setting, and on a page, it is one source with whatever else is of that room."""
    for key, live in ((OFFICE, EVERYBODY), (DESK, LiveRoom(frozenset(PEOPLE[DESK]))),
                      (CARL, LiveRoom(frozenset({CARL}))), (ANNA, LiveRoom(frozenset({ANNA})))):
        given = await _in(key, live, OTHER)
        for source in ("claim", "document_revision", "compute_jobs", ""):
            for room in (HERE, D, W, A):
                assert _open(given, lineage=_from(said(room)), source=source) is _open(
                    given, lineage=_from(message(room)), source=source)
    old, new = (RowFacts("plan", "intention", "committed", "open", UNIT, D, lineage=Lineage.of(
        {ROW: [entry]})) for entry in (message(HERE), said(HERE)))
    assert keeps_scope(new, old) and keeps_scope(old, new)
    with gathering(D):
        note_looked_up(Lineage.of({ROW: [said(D), said(HERE)]}))
        assert looked_up() == Lineage.of({ROW: [said(HERE)]})  # Who asks may carry their own words.
        # A document or a job made of it is no words.
        assert looked_into() == Lineage.of({ROW: [message(D), message(HERE)]})


async def test_what_was_held_of_somebody_before_they_joined_stays_closed_to_them():
    links = (AcquaintanceLink("entity:known", frozenset({CARL}), records=frozenset({"line"})),)
    of_them = {"origin": D, "lineage": _from(
        said(D), LineageEntry("acquaintance", "entity:known"))}
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        given = await _in(key, live, links=links)
        assert not _open(given, **of_them) and not _open(given, **SAID, record="line")
        assert _open(given, **SAID, record="another line")


async def test_nobody_can_look_at_more_than_before():
    """Rooms are listed, and transcripts, files, jobs and pages searched, within `rooms`."""
    for key, live in ((OFFICE, EVERYBODY), (CARL, LiveRoom(frozenset({CARL})))):
        on, off = await _in(key, live), await _in(key, live, OTHER)
        assert on.told == {OFFICE, DESK, HERE, D}
        assert replace(on, told=frozenset()) == off
        assert D not in on.rooms
    _, page = await _readers(UNIT).clearance_of(CARL, UNIT)
    _, before = await _readers(OTHER).clearance_of(CARL, UNIT)
    assert page == before and not any(_open(page, **known) for known in (SAID, AGREED, PLAN))


async def test_a_search_for_whoever_is_here_looks_where_it_may_tell_from():
    for telling, there in ((UNIT, True), (OTHER, False)):
        scope = RetrievalScope(UNIT, HERE, False, frozenset(), frozenset(), None, {},
                               clearance=await _in(OFFICE, EVERYBODY, telling))
        assert (D in (scope.search_rooms or ())) is there


_TYPED = NormalizedMessage("signal", DESK, "group", "invented", "Ben", 1, "at ten", {},
                           typed_words=True)
_IMAGE = MediaRef(platform_id="a", media_type="image/png")


@pytest.mark.parametrize(("change", "marked"), [
    ({}, True), ({"typed_words": False}, False), ({"conversation_type": "dm"}, False),
    ({"voice": True}, False), ({"media": (_IMAGE,)}, False),
    ({"media_blobs": (MediaBlob("a" * 64, "image/png", 1),)}, False),
    ({"body": "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit"},
     False),
], ids=["typed", "its parser does not say so", "a private chat", "a voice", "a file",
        "a file she holds", "a link to a file"])
def test_a_message_is_marked_where_it_is_stored_and_only_if_it_is_words_alone(change, marked):
    arrived = replace(_TYPED, **change)
    over_the_bridge = replace(message_from_dict(message_to_dict(arrived)),
                              media_blobs=arrived.media_blobs)
    for one in (arrived, over_the_bridge):
        assert typed(one) is marked
        assert record_insert_values(one, False, DeliveryStatus.SENT, BEN, None)[
            "typed_words"] is marked
        assert not record_insert_values(one, True, DeliveryStatus.SENT, None, None)["typed_words"]


def test_a_bridge_that_says_nothing_of_it_marks_nothing():
    """WhatsApp's and Instagram's, and what an earlier release left in a queue."""
    sent = message_to_dict(_TYPED)
    assert sent.pop("typed_words") is True
    assert not message_from_dict(sent).typed_words
    assert not message_from_dict({**sent, "typed_words": "yes"}).typed_words
    assert "typed_words" not in message_to_dict(replace(_TYPED, typed_words=False))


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
