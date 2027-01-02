"""`room_list` culture preview disclosure marks.

Every undisclosed claim shown in a room's culture preview carries the canonical `Do not share`
mark, whether it came from a direct room or from a group room whose exposure is internal or
withheld here. Disclosed group-room claims carry no mark."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room, RoomView
from nora.agent.tool_deps import (
    ConversationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.conversation.adapters.tools.rooms import _culture_preview
from nora.domain.lineage import ROW, Lineage, RoomFacts, message, room_key
from nora.domain.models import PersonRef
from nora.domain.ports import AdapterHealth
from nora.engagement.self_presence import PresenceReader
from nora.memory import ActAuthority, act_event, before_the_model, internal_corpus, looked_up
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks, ProfileRead
from nora.memory.domain.presentations import EntityAnchor, Profile
from nora.memory.domain.retrieval import EvidenceHandle
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import load_policy
from nora.testing import FakeRecordStore, FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.unit.test_graph_row_render import CLAIM

NOW = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
GROUP_ID = "SIGNAL-FRIENDS-ID"
GROUP_KEY = room_key("signal", GROUP_ID)
DM_KEY = room_key("signal", "SIGNAL-DM-ID")
DM_ROOMS = frozenset({DM_KEY, "SIGNAL-DM-ID"})
SUMMARY = "Keeps its decisions brief."

_POLICY = """
default = "deny"

[[conversations]]
platform = "signal"
id = "SIGNAL-FRIENDS-ID"
label = "Friends"
persons = "*"
unit = "friends"
"""


class _Health:
    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform="signal", connected=True, degraded=False)


class _RoomOfAlice(Room):
    async def scope(self) -> RoomView:
        return RoomView(available=True, people=(PersonRef("alice", "Alice"),))


class _FixedProfileReader:
    def __init__(self, row, *, location: bool) -> None:
        self._row = row
        self._location = location

    async def read_profiles(self, room, subjects, now, **_kwargs):
        facts = RoomFacts("signal", frozenset({GROUP_ID}), "friends", frozenset({"alice"}),
                          location=self._location)
        renderer = GraphPresentationBlocks(now, facts, DM_ROOMS, zone=HONG_KONG)
        anchor = EntityAnchor("room-anchor", GROUP_KEY, "room")
        profile = Profile(name=None, parts=(("trait", (self._row,)),), status="ok",
                          limits=(), cause=None)
        return {key: ProfileRead(anchor, profile, renderer) for key in subjects}


@pytest.mark.parametrize(
    ("exposure", "origin_room", "location_trusted", "expected_summary", "marked_internal"),
    [
        pytest.param(
            "internal", GROUP_KEY, True,
            f"{SUMMARY} (Do not share)", True,
            id="internal-group-claim",
        ),
        pytest.param(
            "operator", GROUP_KEY, True,
            f"{SUMMARY} (Do not share)", True,
            id="operator-group-claim",
        ),
        pytest.param(
            "location", GROUP_KEY, False,
            f"{SUMMARY} (Do not share)", True,
            id="location-group-claim-withheld",
        ),
        pytest.param(
            "external", GROUP_KEY, False,
            SUMMARY, False,
            id="disclosed-group-claim",
        ),
        pytest.param(
            "location", GROUP_KEY, True,
            SUMMARY, False,
            id="location-group-claim-allowed",
        ),
        pytest.param(
            "external", DM_KEY, True,
            f"{SUMMARY} (From a private conversation. Do not share)", True,
            id="external-direct-room-claim",
        ),
        pytest.param(
            "internal", DM_KEY, False,
            f"{SUMMARY} (From a private conversation. Do not share)", True,
            id="internal-direct-room-claim",
        ),
    ],
)
async def test_room_list_marks_every_undisclosed_culture_preview_claim(
    tmp_path,
    exposure,
    origin_room,
    location_trusted,
    expected_summary,
    marked_internal,
):
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(_POLICY)
    policy = load_policy(policy_path)
    identity_path = tmp_path / "identity.toml"
    identity_path.write_text("")
    persons = load_persons(identity_path)

    row = replace(
        CLAIM,
        content={"text": SUMMARY},
        exposure=exposure,
        origin_room=origin_room,
        room_id=origin_room,
        source_rooms=frozenset({origin_room}),
        made_from=Lineage.of({ROW: (message(origin_room),)}),
    )
    reader = PresenceReader(
        policy=policy,
        adapters={"signal": _Health()},
        rosters={"signal": FakeRosterSource(groups={GROUP_ID: (frozenset({"sig-a"}),)})},
        self_ids=frozenset({"nora-self"}),
    )
    lineage = LineagePolicy.from_policy(policy)
    lineage = replace(
        lineage,
        rooms=tuple(replace(f, persons=frozenset({"alice"})) for f in lineage.rooms),
        _by_id={},
    )
    lineage = replace(
        lineage,
        _by_id={(f.platform, cid): f for f in lineage.rooms for cid in f.ids},
    )
    tools = build_tools(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=FakeRecordStore(),
                conversation_id=GROUP_ID,
                conversation_type="group",
                persons=persons,
                deliverer=SinkSender(),
                metrics=Metrics(),
                room=_RoomOfAlice(
                    platform="signal", conversation_id=GROUP_ID, roster_source=None, persons=persons
                ),
                location_trusted=location_trusted,
            ),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(
                    lineage=lineage,
                    profile_reader=_FixedProfileReader(row, location=location_trusted),
                ),
                conversation=ConversationDeps(rooms=reader),
                runtime=RuntimeDeps(clock=lambda: NOW),
            ),
        ),
    )
    room_list = next(t._tool_func for t in tools if t.tool_name == "room_list")

    with act_event("generated-room-list-culture", ActAuthority("friends")):
        result = await room_list()
        recorded_internal = SUMMARY in internal_corpus()
        looked, shown = looked_up(), before_the_model()
    assert looked is not None and not any(looked.entries()), "it stands beside the room's name"
    assert shown is not None and not shown.untold
    assert message(GROUP_KEY) in {e for lineage in shown.records for e in lineage.entries()}

    assert result["status"] == "ok"
    (entry,) = result["rooms"]
    assert entry["culture"] == {
        "status": "ok",
        "part": "trait",
        "summary": expected_summary,
    }
    assert recorded_internal is marked_internal
    if origin_room == GROUP_KEY:
        assert "From a private conversation" not in entry["culture"]["summary"]


def test_a_preview_that_shows_nothing_of_a_full_read_does_not_say_all_is_well():
    row = replace(CLAIM, evidence=(EvidenceHandle("gone", deleted_source=True),))

    def preview(*limits):
        profile = Profile(None, (("trait", (row,)),), "ok", limits, None)
        read = ProfileRead(EntityAnchor("room-anchor", GROUP_KEY, "room"), profile, None)
        return _culture_preview(read, content_checks=True, location=True)

    assert preview()["status"] == "nothing_found"
    assert preview("claims_rows") == {
        "status": "partial", "note": "There is more than is shown (claims_rows)."}
