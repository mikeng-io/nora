"""The head reader is scoped before lookup, including when the collector is absent."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nora.agent.room import Room, RoomView
from nora.agent.tools import build_tool_specs
from nora.app.wake_floor import WakeRoomFloor
from nora.domain.activity import MAX_TITLE_CHARS, Activity, Milestone, fold
from nora.domain.activity_emission import disposition
from nora.domain.blocks import ContextBlock
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, LiveRoom, RenderRoom, RoomFacts
from nora.domain.models import PersonRef
from nora.memory.adapters.retrieval_scope import _permits, unit_permits
from nora.memory.domain.retrieval import RetrievalScope
from nora.obs.metrics import Metrics
from nora.people.adapters.tools import _activity_tools
from nora.persons import Persons
from nora.testing import FakeRosterSource
from nora.testing.context_blocks import compose_fixture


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
    assert disposition("session_ended") == "record_only"
    assert disposition("session_ended", sustained=True) == "ordinary"


async def test_today_stops_at_now_and_dm_stops_at_the_asker():
    now = datetime(2026, 2, 1, 4, tzinfo=UTC)
    a, b = PersonRef("a", "Alpha"), PersonRef("b", "Beta")
    room = SimpleNamespace(
        tagger=a, platform="signal", scope=AsyncMock(return_value=RoomView(True, (a, b)))
    )
    activity = SimpleNamespace(
        room_members=AsyncMock(return_value={"a", "b"}),
        timeline=AsyncMock(return_value={"status": "ok"}),
    )
    _, query = _activity_tools(
        SimpleNamespace(
            room=room,
            rooms=SimpleNamespace(activity=activity),
            conversation_type="dm",
            bound_conversation_id="room",
            _unit=lambda: "unit",
            now_fn=lambda: now,
            historical=False,
            metrics=Metrics(),
        )
    )
    assert (await query(interval=["2026-02-01"] * 2))["status"] == "ok"
    activity.timeline.assert_awaited_once_with(
        "unit",
        {"a": "Alpha"},
        now,
        "signal",
        "room",
        datetime(2026, 1, 31, 16, tzinfo=UTC),
        now,
        historical=False,
    )
    assert (await query(names=["Beta"], at=now.isoformat()))["status"] == "nothing_found"
    assert (await query(interval=["2026-02-01", "2026-02-01T14:00"]))["status"] == "unavailable"
    activity.timeline.assert_awaited_once()


async def test_direct_floor_distinguishes_failed_hidden_and_idle():
    a, b = PersonRef("a", "Alpha"), PersonRef("b", "Beta")
    now = datetime(2026, 2, 1, tzinfo=UTC)
    live = AsyncMock()
    floor = SimpleNamespace(
        _presence=SimpleNamespace(activity=SimpleNamespace(live=live)),
        _room_at=None,
        _screen=lambda _: None,
    )
    base = ContextBlock("presence", compose_fixture("spatial"))

    async def render():
        block = await WakeRoomFloor._digital(
            floor, base, "unit", [RoomView(True, (a, b))], now, "a"
        )
        live.assert_awaited_with("unit", {"a": "Alpha"}, now)
        return str(block.body)

    row = {"person": "Alpha", "source": "generated", "observed_at": now.isoformat()}
    live.side_effect = [
        OSError(),
        [dict(row, visibility="private_hidden")],
        [dict(row, visibility="unavailable")],
        [dict(row, visibility="observed", availability="idle", activities=[])],
    ]
    assert "Digital activity unavailable" in await render()
    assert "profile hidden" in await render()
    assert "generated" in (unavailable := await render()) and "unavailable" in unavailable
    assert "idle" in await render()
    floor._room_at = now
    assert await WakeRoomFloor._digital(floor, base, "unit", [RoomView(True, (a,))], now) is base
    assert live.await_count == 4


def test_play_requires_live_participants_and_a_single_dm_holder():
    room = RoomFacts("signal", frozenset({"room"}), "unit", frozenset("ab"))

    def permits(ids, live, direct=False):
        lineage = Lineage.of({ROW: tuple(LineageEntry(PLAY, p) for p in ids)})
        return _permits(
            lineage.to_json(),
            RenderRoom(room, live=live),
            origin=None,
            source="activity_session",
            reading_room="room",
            dm_rooms=frozenset({"room"}) if direct else frozenset(),
        )

    both = LiveRoom(frozenset("ab"))
    assert permits("ab", both)
    assert not permits("ab", LiveRoom(frozenset("a")))
    assert not permits("a", LiveRoom(frozenset("ab"), degraded=True))
    assert not permits("a", LiveRoom(frozenset("ab"), available=False))
    assert not permits("ab", both, direct=True)
    assert not permits("a", both, direct=True)


async def test_activity_titles_normalise_cap_and_screen_on_wake_floor():
    dirty = Activity("playing", "Line1\n\tLine2\x00 " + "x" * 200)
    assert "\n" not in dirty.title and "\t" not in dirty.title and "\x00" not in dirty.title
    assert dirty.title.startswith("Line1 Line2 ") and len(dirty.title) == MAX_TITLE_CHARS
    milestone = Milestone("unlock", "ev-1", "Badge\r\nTitle " + "y" * 200)
    assert milestone.title.startswith("Badge Title ") and len(milestone.title) == MAX_TITLE_CHARS

    a = PersonRef("a", "Alpha")
    now = datetime(2026, 2, 1, tzinfo=UTC)
    live = AsyncMock(return_value=[{
        "person": "Alpha",
        "source": "discord",
        "observed_at": now.isoformat(),
        "visibility": "observed",
        "availability": "online",
        "activities": [
            {"kind": "playing", "title": "Safe Game"},
            {"kind": "playing", "title": "POISONED_INJECTION"},
        ],
    }])
    floor = SimpleNamespace(
        _presence=SimpleNamespace(activity=SimpleNamespace(live=live)),
        _room_at=None,
        _screen=lambda text: "flagged" if "POISONED_INJECTION" in text else None,
    )
    block = await WakeRoomFloor._digital(
        floor, ContextBlock("presence", compose_fixture("spatial")), "unit",
        [RoomView(True, (a,))], now,
    )
    rendered = str(block.body)
    assert "Safe Game" in rendered and "POISONED_INJECTION" not in rendered


def test_unit_permits_requires_play_participants_in_shared_unit_audience():
    scope = RetrievalScope(
        "unit", "", False, frozenset(), frozenset(), None, {},
        search_rooms=frozenset({"signal:room"}),
        whole_unit=True,
        play_audience=frozenset({"a", "b"}),
    )
    shared = Lineage.of({ROW: (LineageEntry(PLAY, "a"),)}).to_json()
    dm_only = Lineage.of({ROW: (LineageEntry(PLAY, "d"),)}).to_json()
    coplay_mixed = Lineage.of({ROW: (LineageEntry(PLAY, "a"), LineageEntry(PLAY, "d"))}).to_json()
    assert unit_permits(scope, "activity_session", None, shared)
    assert not unit_permits(scope, "activity_session", None, dm_only)
    assert not unit_permits(scope, "rollup_coplay", None, coplay_mixed)
