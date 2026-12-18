"""The head reader is scoped before lookup, including when the collector is absent."""

import pytest

from nora.agent.room import Room
from nora.agent.tools import build_tool_specs
from nora.domain.activity import Activity, fold
from nora.domain.activity_emission import disposition
from nora.domain.models import PersonRef
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import FakeRosterSource


@pytest.mark.parametrize("failed", [True, False])
async def test_unwired_or_unreadable_never_means_idle(failed):
    person = PersonRef("generated", "Generated")
    persons = Persons({person.person_id: person}, {("signal", "member"): person.person_id})
    room = Room(
        platform="signal",
        conversation_id="room",
        persons=persons,
        tagger=person,
        roster_source=FakeRosterSource(groups={"room": (frozenset({"member"}),)}, fail=failed),
    )
    metrics = Metrics()
    tools = build_tool_specs(
        store=None,
        conversation_id="room",
        conversation_type="group",
        persons=persons,
        deliverer=None,
        metrics=metrics,
        room=room,
        transit_source=None,
        supplied_unit="generated",
    )
    for spec in tools:
        if spec.name not in {"activity_read", "activity_query"}:
            continue
        result = await spec.call(names=["Generated"])
        assert result["status"] == "unavailable" and result["note"]
        assert metrics.get("nora_tool_calls_total", tool=spec.name, status="unavailable") == 1
        if not failed:
            assert (await spec.call(names=["unknown"]))["status"] == "nothing_found"


def test_track_changes_share_one_listening_session():
    sessions = []
    changes = []
    for second in range(120):
        changes.extend(fold(sessions, (Activity("listening", str(second)),), second * 1000))
    assert [event for event, _ in changes] == ["session_began"]
    assert sessions[0].title == "Listening"
    assert disposition("availability") == "ignore"
    assert disposition("session_began") == "record_only"
    assert disposition("session_began", watched=True) == "ordinary"
    assert disposition("session_began", together=True) == "ordinary"
    assert disposition("session_ended") == "ordinary"
