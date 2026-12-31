"""What is marked as administration in the portal room: no platform authenticates an account there,
so it is refused and leads to the control panel (docs/design/identity/administration.md)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from nora.domain.lineage import PORTAL
from nora.domain.managed import Outcome, OutcomeStatus
from nora.domain.models import EditTarget, NormalizedMessage
from nora.people import RoomManagement, RoomRequest, marked_in_the_portal


def _in_the_portal(body: str, **fields: Any) -> NormalizedMessage:
    return NormalizedMessage(PORTAL, "person_op", "dm", "person_op", None, 1, body,
                             {"client_sign_in": "one"}, **fields)


def test_only_a_fresh_mark_from_the_portal_room_administers_there() -> None:
    assert marked_in_the_portal(_in_the_portal("!!! register this room"))
    assert marked_in_the_portal(_in_the_portal(" !!!member remove @someone"))
    for message in (
        _in_the_portal("what is !!!"), _in_the_portal(""),
        _in_the_portal("!!!link"), _in_the_portal(" !!!Unlink "),  # a holder's own act
        _in_the_portal("!!! yes", edit_of=EditTarget(message_id="m")),
        replace(_in_the_portal("!!! yes"), platform="signal"),
    ):
        assert not marked_in_the_portal(message), message.body


async def test_nothing_is_administered_from_the_portal_room_by_command_or_tool() -> None:
    rooms, asked = RoomManagement(None), _in_the_portal("!!!member add @someone")
    said = rooms.parse(asked)
    assert isinstance(said, str) and "control panel" in said
    refused = await rooms.invoke(asked, RoomRequest(kind="add"))
    assert isinstance(refused, Outcome)
    assert (refused.status, refused.detail) == (OutcomeStatus.DENIED, "portal-room")
    assert rooms.render(refused) == said
