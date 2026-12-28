"""The member authority's row rule: each row is shown only when every limit is established."""

from dataclasses import replace
from typing import Any

import pytest

from nora.domain.acquaintances import Before
from nora.domain.identity import room_handle
from nora.domain.lineage import ROW, Lineage, LineageEntry, message
from nora.memory.domain.member_scope import (
    MemberScope,
    Place,
    deed_account_permits,
    evidence_rooms,
    member_permits,
    shared_room,
)

GROUP = "signal:group"
HIDDEN = "signal:hidden"
OWN_DM = "signal:dm-alice"
BOB_DM = "signal:dm-bob"
SCOPE = MemberScope(
    unit="family", viewer="alice", viewer_ids=frozenset({"alice", "alice-old"}),
    rooms=frozenset({GROUP}), direct=True, location_rooms=frozenset(),
)
PLACES: dict[str, Place] = {
    GROUP: (GROUP, None), "group": (GROUP, None), HIDDEN: (HIDDEN, None),
    OWN_DM: (OWN_DM, "alice"), BOB_DM: (BOB_DM, "bob"),
}


def _row(**image: Any) -> dict[str, Any]:
    return {"exposure": "external", "origin_room": GROUP, **image}


def _permits(image: dict[str, Any], *, source: str = "claim", scope: MemberScope = SCOPE,
             removed: bool = False, social_blocked: bool = False) -> bool:
    return member_permits(scope, source=source, image=image, places=PLACES,
                          removed=removed, social_blocked=social_blocked)


def _lineage(*rooms: str) -> list[Any] | dict[str, Any]:
    return Lineage.of({ROW: [message(room) for room in rooms]}).to_json()


@pytest.mark.parametrize("image", [
    _row(),
    _row(origin_room=OWN_DM),
    _row(origin_room=None),
    _row(part="fact", identities=["alice-old"]),
    _row(part="situation", identities=["bob"]),
    _row(lineage=_lineage(GROUP)),
    _row(origin_room="group", lineage=_lineage(GROUP)),
])
def test_member_admits_a_row_from_one_room_they_may_view_or_their_own_direct_room(image):
    assert _permits(image)


@pytest.mark.parametrize(("case", "image", "kwargs"), [
    ("room they may not view", _row(origin_room=HIDDEN), {}),
    ("another person's direct room", _row(origin_room=BOB_DM), {}),
    ("lineage entry in another direct room", _row(lineage=_lineage(BOB_DM)), {}),
    ("own direct room mixed with a shared room (DEC-334)", _row(lineage=_lineage(OWN_DM)), {}),
    ("another person's fact", _row(part="fact", identities=["bob"]), {}),
    ("a fact about the viewer and another", _row(part="fact", identities=["alice", "bob"]), {}),
    ("a lesson", _row(part="lesson"), {}),
    ("internal", _row(exposure="internal"), {}),
    ("operator", _row(exposure="operator"), {}),
    ("location with location off", _row(exposure="location"), {}),
    ("hidden or forgotten", _row(), {"removed": True}),
    ("social opt-out", _row(), {"social_blocked": True}),
    ("presence lineage", _row(lineage=[["presence", "bob", GROUP]]), {}),
    ("lineage that does not parse", _row(origin_room=None, lineage="garbage"), {}),
    ("an entry with no origin", _row(origin_room=None, lineage=[["unresolved", None, None]]), {}),
    ("an empty section on a roomless row", _row(origin_room=None, lineage={"body": []}), {}),
    ("a dm message whose holder is unknown", _row(origin_room=GROUP, conversation_type="dm"), {}),
    ("an unresolved room", _row(origin_room="signal:unknown"), {}),
    ("direct room without direct", _row(origin_room=OWN_DM),
     {"scope": replace(SCOPE, direct=False)}),
])
def test_member_refuses_what_it_cannot_establish(case, image, kwargs):
    assert not _permits(image, **kwargs), case


def test_member_refuses_a_unit_row_to_a_viewer_with_no_room_and_no_direct():
    bare = MemberScope(unit="family", viewer="alice", viewer_ids=frozenset({"alice"}),
                       rooms=frozenset(), direct=False)
    assert not _permits(_row(origin_room=None), scope=bare)


def test_a_deed_row_is_refused_and_its_account_is_judged_apart():
    deed = _row(exposure="internal")
    # Never the deed row, whatever its exposure says.
    assert not _permits(deed, source="graph_deed")
    assert not _permits(_row(), source="graph_deed")

    def account(image, **kwargs):
        return deed_account_permits(SCOPE, image=image, places=PLACES, **{
            "removed": False, "social_blocked": False, **kwargs})

    assert account(deed)
    for case, image, kwargs in (
        ("roomless", {**deed, "origin_room": None}, {}),
        ("another's direct room", {**deed, "origin_room": BOB_DM}, {}),
        ("room they may not view", {**deed, "origin_room": HIDDEN}, {}),
        ("operator", {**deed, "exposure": "operator"}, {}),
        ("revoked", deed, {"removed": True}),
        ("social opt-out", deed, {"social_blocked": True}),
    ):
        assert not account(image, **kwargs), case


def test_member_never_shows_a_handoff_note():
    assert not _permits(_row(output_kind="handoff_note"), source="nora_pass_output")


def test_location_row_passes_only_where_its_room_has_location_on():
    located = replace(SCOPE, location_rooms=frozenset({GROUP}))
    assert _permits(_row(exposure="location"), scope=located)


def test_a_row_from_several_rooms_passes_only_who_may_view_every_one():
    other = "signal:other"
    row = _row(origin_room=None, lineage=_lineage(GROUP, other))

    def passes(image: dict[str, Any], **scope: Any) -> bool:
        return member_permits(
            replace(SCOPE, **scope), source="edge", image=image, removed=False,
            places={**PLACES, other: (other, None)}, social_blocked=False)

    assert passes(row, rooms=frozenset({GROUP, other}))
    assert not passes(row, rooms=frozenset({GROUP}))
    # Where somebody is stays out as soon as one of the rooms has location off.
    located = {**row, "exposure": "location"}
    both = frozenset({GROUP, other})
    assert passes(located, rooms=both, location_rooms=both)
    assert not passes(located, rooms=both, location_rooms=frozenset({GROUP}))


def test_evidence_rooms_reads_origin_and_every_entry():
    nested = [LineageEntry("message", None, GROUP, (message(OWN_DM),)).to_json()]
    assert evidence_rooms(GROUP, nested) == frozenset({GROUP, OWN_DM})
    assert evidence_rooms(None, None) == frozenset()


def test_a_row_from_the_viewers_direct_room_and_another_room_is_refused_even_to_its_holder():
    mixed = _row(origin_room=OWN_DM, lineage=_lineage(GROUP))
    assert _permits(_row(origin_room=OWN_DM))
    assert not _permits(mixed)


def test_a_roomless_location_row_is_refused_even_where_a_room_has_location_on():
    located = replace(SCOPE, location_rooms=frozenset({GROUP}))
    assert not _permits(_row(origin_room=None, exposure="location"), scope=located)
    assert _permits(_row(origin_room=None), scope=located)


def test_an_ended_intention_is_judged_by_its_own_exposure():
    ended = _row(state="ended")
    assert _permits(ended, source="intention")
    assert not _permits({**ended, "exposure": "internal"}, source="intention")
    assert not _permits({**ended, "origin_room": BOB_DM}, source="intention")


def test_a_learned_skill_is_judged_on_its_evidence_and_a_lesson_never_passes():
    assert _permits(_row(part="skill"))
    assert not _permits(_row(part="skill", origin_room=HIDDEN))
    assert not _permits(_row(part="lesson"))


def test_a_room_is_named_by_its_handle_only_where_access_grants_it_and_it_is_shared():
    scope = replace(SCOPE, known={key: key for key in (GROUP, HIDDEN, OWN_DM)},
                    direct_rooms=frozenset({OWN_DM}), own_rooms=frozenset({OWN_DM}))
    granted = {("signal", "group"): "family", ("signal", "dm-alice"): "family",
               ("signal", "hidden"): "another-unit"}
    named = {key: shared_room(scope, granted, room_handle(key))
             for key in (GROUP, HIDDEN, OWN_DM, BOB_DM)}
    assert named == {GROUP: GROUP, HIDDEN: None, OWN_DM: None, BOB_DM: None}


@pytest.mark.parametrize(("before", "shown"), [
    (Before(), True), (Before(frozenset({"entity:of-alice"})), False),
    (Before(frozenset({"entity:of-bob"})), True), (Before(unread=True), False)])
def test_what_tells_of_an_acquaintance_is_shown_unless_it_is_the_viewer(before, shown):
    told = [["message", None, GROUP], ["acquaintance", "entity:of-alice", None]]
    scope = replace(SCOPE, before=before)
    assert _permits(_row(lineage=told), scope=scope) is shown
    assert _permits(_row(lineage=_lineage(GROUP)), scope=scope)
    assert deed_account_permits(scope, image=_row(lineage=told, exposure="internal"),
                                places=PLACES, removed=False, social_blocked=False) is shown
