"""The one notice of `management`: a closed set of collections, each told to one kind of people."""

from __future__ import annotations

from typing import Any, get_args

import pytest

from nora.domain.access_contract import Action, ResourceAddress, ResourceKind
from nora.domain.api import ContractName
from nora.domain.changes import (
    CHANGE_SHAPES,
    MANAGEMENT_TOLD,
    Change,
    ManagementCollection,
    Told,
    decode_change,
    encode_change,
    feed_of,
    management_notice,
)

PLACE = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-hikers")
WHERE: dict[Told, dict[str, Any]] = {
    Told.SEERS: {"person": "person-ada"},
    Told.VIEWERS: {"room": "room-handle"},
    Told.HOLDER: {"person": "person-ada"},
    Told.MANAGERS: {"resource": PLACE, "actions": [Action.VIEW, Action.MANAGE_GRANTS]},
}


def test_every_collection_of_the_closed_set_is_told_to_somebody_and_crosses_postgres() -> None:
    assert set(get_args(ManagementCollection)) == set(MANAGEMENT_TOLD)
    shapes = [shape.collections for shape in CHANGE_SHAPES.values()
              if shape.contract is ContractName.MANAGEMENT]
    assert sorted(name for shape in shapes for name in shape) == sorted(MANAGEMENT_TOLD)
    for name, told in MANAGEMENT_TOLD.items():
        notice = management_notice(name, **WHERE[told])
        assert feed_of(notice) is not None and decode_change(encode_change(notice)) == notice
        assert notice.contract is ContractName.MANAGEMENT


def test_a_notice_names_its_collections_and_its_place_in_one_shape() -> None:
    assert management_notice("links", "accounts", person="person-ada") == Change(
        ContractName.MANAGEMENT, ("accounts", "links"), ("person-ada",))
    assert management_notice("statements", "people", "subjects", resource=PLACE,
                             actions=[Action.VIEW, Action.DELEGATE, Action.VIEW]).scope == (
        "group_room", "signal/conv-hikers", "delegate", "view")
    assert management_notice("resources", resource=PLACE).scope == PLACE_SCOPE


PLACE_SCOPE = ("group_room", "signal/conv-hikers")


@pytest.mark.parametrize(("collections", "where"), [
    ((), {"person": "person-ada"}),
    (("accounts",), {}),
    (("accounts",), {"room": "room-handle"}),
    (("accounts", "identities"), {"person": "person-ada"}),  # told to different people
    (("rooms",), {"person": "person-ada"}),
    (("identities",), {"room": "room-handle"}),
    (("identities",), {"person": "person-ada", "room": "room-handle"}),
    (("accounts",), {"person": "person-ada", "actions": [Action.VIEW]}),
    (("statements",), {"resource": PLACE}),  # whose statements changed decides who is told
    (("resources", "statements"), {"resource": PLACE}),
    (("statements",), {"person": "person-ada"}),
])
def test_a_notice_that_names_nobody_in_particular_is_refused(
    collections: Any, where: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="one place"):
        management_notice(*collections, **where)
