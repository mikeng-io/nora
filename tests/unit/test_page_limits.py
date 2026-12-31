"""What a page leaves out whoever may know it, and which rooms it may name."""

from typing import Any

import pytest

from nora.domain.clearance import for_nobody
from nora.domain.identity import room_handle
from nora.memory.domain.member_scope import MemberScope, room_refs, shared_room
from nora.memory.domain.page_limits import on_a_page, told_as_account, told_beside_a_picture

GROUP, HIDDEN, CHAT = "signal:group", "signal:hidden", "portal:anna"


def _row(**image: Any) -> dict[str, Any]:
    return {"exposure": "external", "origin_room": GROUP, **image}


@pytest.mark.parametrize(("source", "image", "held"), [
    ("claim", _row(), True),
    ("claim", _row(exposure="location"), True),
    ("claim", _row(exposure="internal"), False),
    ("claim", _row(exposure="operator"), False),
    ("claim", _row(part="fact", identities=["anna-before"]), True),
    ("claim", _row(part="fact", identities=["ben"]), False),
    ("claim", _row(part="guess", identities=["anna", "ben"]), False),
    ("claim", _row(part="situation", identities=["ben"]), True),
    ("claim", _row(part="skill"), True),
    ("claim", _row(part="lesson"), False),
    ("claim", _row(part="sighting", identities=["anna"]), False),
    ("intention", _row(state="ended"), True),
    ("graph_deed", _row(), False),
    ("nora_pass_output", _row(output_kind="handoff_note"), False),
    ("messages", _row(conversation_type="group"), True),
    ("messages", _row(conversation_type="dm"), False),
    ("messages", _row(conversation_type="dm", origin_room=CHAT), True),
])
def test_a_page_holds_only_what_is_for_a_page(source, image, held):
    assert on_a_page(source, image, viewer_ids=frozenset({"anna", "anna-before"}),
                     private=frozenset({CHAT})) is held


def test_a_deed_is_told_as_its_account_and_a_face_beside_its_picture_alone():
    deed = _row(exposure="internal")
    assert told_as_account("graph_deed", deed)
    assert not told_as_account("graph_deed", {**deed, "origin_room": None})
    assert not told_as_account("graph_deed", {**deed, "exposure": "operator"})
    assert told_as_account("claim", {**deed, "origin_room": None}), "a skill of the whole unit"
    assert told_beside_a_picture(_row(part="sighting"))
    assert not told_beside_a_picture(_row(part="sighting", exposure="internal"))
    assert not told_beside_a_picture(_row(part="fact"))


def test_a_room_is_named_by_its_handle_only_where_access_grants_it_and_it_is_shared():
    scope = MemberScope(
        unit="family", viewer_ids=frozenset({"anna"}), clearance=for_nobody(frozenset()),
        known={GROUP: GROUP, "group": GROUP, HIDDEN: HIDDEN})
    granted = {("signal", "group"): "family", ("portal", "anna"): "family",
               ("signal", "hidden"): "another-unit"}
    named = {key: shared_room(scope, granted, room_handle(key))
             for key in (GROUP, HIDDEN, CHAT, "signal:elsewhere")}
    assert named == {GROUP: GROUP, HIDDEN: None, CHAT: None, "signal:elsewhere": None}
    assert room_refs(scope, GROUP) == ("group", GROUP)
