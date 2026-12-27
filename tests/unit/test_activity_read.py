"""The head reader is scoped before lookup, including when the collector is absent."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room, RoomView
from nora.agent.tools import build_tool_specs
from nora.app.wake_floor import WakeRoomFloor
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.activity import MAX_TITLE_CHARS, Activity, Milestone, fold
from nora.domain.activity_emission import disposition
from nora.domain.blocks import ContextBlock
from nora.domain.identity import Identifier
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry, LiveRoom, RenderRoom, RoomFacts
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.memory.adapters.retrieval_scope import RetrievalAccess, _permits
from nora.memory.domain.retrieval import ReadingRoom, RetrievalScope
from nora.obs.metrics import Metrics
from nora.people.adapters.tools import _activity_tools
from nora.people.app.managed import ManagedServices
from nora.persons import Persons
from nora.testing import FakeRosterSource
from nora.testing.context_blocks import compose_fixture
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord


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
            scope=RetrievalScope("unit", "room", direct, frozenset(), frozenset(), None, {},
                                 unit_present=True),
        )

    both = LiveRoom(frozenset("ab"))
    assert permits("ab", both)
    assert not permits("ab", LiveRoom(frozenset("a")))
    assert not permits("a", LiveRoom(frozenset("ab"), degraded=True))
    assert not permits("a", LiveRoom(frozenset("ab"), available=False))
    assert not permits("ab", both, direct=True)
    assert not permits("a", both, direct=True)


async def test_activity_titles_normalise_cap_and_screen_on_wake_floor():
    dirty = Activity("playing", "Line1\n\tLine2\x00\u202e\u200b\u009b " + "x" * 200)
    assert all(ch not in dirty.title for ch in ("\n", "\t", "\x00", "\u202e", "\u200b", "\u009b"))
    assert dirty.title.startswith("Line1 Line2 ") and len(dirty.title) == MAX_TITLE_CHARS
    assert Activity("playing", "\u200b\u202e\u009b").title == ""
    milestone = Milestone("unlock", "ev-1", "Badge\r\n\u202eTitle " + "y" * 200)
    assert "\u202e" not in milestone.title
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
            {"kind": "playing", "title": "Safe\u202e\u200b\u009bGame"},
            {"kind": "playing", "title": "\u200b\u202e"},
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
    assert "playing Safe Game" in rendered and "POISONED_INJECTION" not in rendered
    assert all(ch not in rendered for ch in ("\u202e", "\u200b", "\u009b"))
    assert "playing Safe Game," not in rendered


def _unit_permits(scope, source, raw):
    return _permits(raw, RenderRoom(None), origin=None, source=source, scope=scope)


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
    assert _unit_permits(scope, "activity_session", shared)
    assert not _unit_permits(scope, "activity_session", dm_only)
    assert not _unit_permits(scope, "rollup_coplay", coplay_mixed)


async def test_managed_whole_unit_play_audience_requires_shared_viewable_room():
    unit = Scope(ScopeKind.UNIT, "u1")
    ws = Scope(ScopeKind.WORKSPACE, "w1")
    dm_active_id = str(UUID(int=31))
    dm_suspended_id = str(UUID(int=32))
    shared_room = Scope(ScopeKind.ROOM, room_scope_id("signal", "g1"))
    solo_room = Scope(ScopeKind.ROOM, room_scope_id("signal", "g-solo"))
    dm_active = Scope(ScopeKind.ROOM, room_scope_id("signal", dm_active_id))
    dm_suspended = Scope(ScopeKind.ROOM, room_scope_id("signal", dm_suspended_id))
    bindings = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={
            shared_room.id: (unit.id, False),
            solo_room.id: (unit.id, False),
            dm_active.id: (unit.id, False),
            dm_suspended.id: (unit.id, False),
        },
        units={unit.id: ws.id},
        workspaces={ws.id},
    )
    services = ManagedServices(
        bindings, statements, grants, topology, FakeIdentityRegistry(), FakeLinkRequests(),
    )

    async def enroll(pid, scope, *, lifecycle=PersonLifecycle.ACTIVE, ident=None, grant=True):
        aci = ident or str(UUID(int=100 + len(bindings.people)))
        account = ManagedAccount(
            f"acct-{pid}", pid, "signal",
            frozenset({Identifier("signal", "uuid", aci)}), AccountState.BOUND,
        )
        await bindings.register(
            person=ManagedPerson(pid, lifecycle, display_name=f"Member {pid}"),
            account=account,
            membership=ManagedMembership(pid, scope, MembershipState.MEMBER, "test"),
        )
        if grant:
            addr = await topology.address_of(scope)
            assert addr is not None
            await statements.change(
                add=(
                    Statement(Identity(pid), Action.SPEAK, addr, Effect.ALLOW, authored()),
                    Statement(Identity(pid), Action.VIEW, addr, Effect.ALLOW, authored()),
                ),
                operation_id=f"grant-{pid}",
            )

    await enroll("a", shared_room)
    await enroll("b", shared_room)
    await bindings.add_alias(former_id="old-a", person_id="a")
    await enroll("restricted", shared_room)
    shared_addr = await topology.address_of(shared_room)
    assert shared_addr is not None
    await statements.change(
        add=(Statement(Identity("restricted"), Action.VIEW, shared_addr, Effect.DENY, authored()),),
        operation_id="deny-restricted",
    )
    await enroll("solo", solo_room)
    await enroll(
        "dm-susp", dm_suspended, lifecycle=PersonLifecycle.SUSPENDED, ident=dm_suspended_id,
    )
    await enroll("dm-act", dm_active, ident=dm_active_id)
    await enroll("unit-only", unit)
    await services.authority.publish()

    direct = await services.access.direct_addresses("signal")
    assert dm_active_id in direct and dm_suspended_id not in direct

    rooms = (
        RoomFacts("signal", frozenset({"g1"}), unit.id, None, primary_id="g1"),
        RoomFacts("signal", frozenset({"g-solo"}), unit.id, None, primary_id="g-solo"),
        RoomFacts(
            "signal", frozenset({dm_suspended_id}), unit.id, None, primary_id=dm_suspended_id,
        ),
        RoomFacts("signal", frozenset({dm_active_id}), unit.id, None, primary_id=dm_active_id),
    )
    reader = RetrievalAccess(services.access, LineagePolicy(rooms=rooms, _access=services.access))
    target, scope, _ = await reader.authority(
        ReadingRoom("", "", expected_unit=unit.id, whole_unit=True), frozenset(), None,
    )
    assert scope.play_audience == frozenset({"a", "old-a", "b"})
    assert not target.unknown_members
    assert {"signal:g1", "signal:g-solo"} <= scope.document_rooms
    for address in (dm_active_id, dm_suspended_id):
        assert f"signal:{address}" not in scope.document_rooms | scope.search_rooms
    for allowed_ids in (("a",), ("old-a",), ("b",), ("a", "b")):
        raw = Lineage.of({ROW: tuple(LineageEntry(PLAY, p) for p in allowed_ids)}).to_json()
        assert _unit_permits(scope, "activity_session", raw)
    for denied_ids in (
        ("restricted",), ("solo",), ("dm-susp",), ("dm-act",), ("unit-only",), ("b", "dm-susp"),
    ):
        raw = Lineage.of({ROW: tuple(LineageEntry(PLAY, p) for p in denied_ids)}).to_json()
        assert not _unit_permits(scope, "activity_session", raw)

    await bindings.hold_identity(person_id="b", operation_id="fixture-publication")
    held, _, _ = await reader.authority(
        ReadingRoom("", "", expected_unit=unit.id, whole_unit=True), frozenset(), None,
    )
    assert held.unknown_members

    grants.down = True
    degraded, degraded_scope, _ = await reader.authority(
        ReadingRoom("", "", expected_unit=unit.id, whole_unit=True), frozenset(), None,
    )
    assert degraded_scope.play_audience == frozenset()
    assert degraded.unknown_members
    assert degraded_scope.document_rooms == frozenset()
    assert not _unit_permits(
        degraded_scope, "activity_session",
        Lineage.of({ROW: (LineageEntry(PLAY, "a"),)}).to_json(),
    )
