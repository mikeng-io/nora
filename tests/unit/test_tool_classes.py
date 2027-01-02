"""Tool classes, pass-level access derivation, replay bounds, direct looks and proactive summary."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_DNS, uuid5

import pytest
import tiktoken

from nora.access import IdentityAccess
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import tools_in_classes
from nora.agent.catalog.model import TOOL_CLASSES, NativeTool
from nora.agent.dreamer import RegistryToolSource
from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.surface import MUSIC_TOOLS, PASS_CLASSES, ToolScope
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    MediaDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
)
from nora.app.composition_readers import scope_home_rooms
from nora.app.documents_service import DocumentService
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_lookups import WakeLookups
from nora.computer.wire import _computer_scope_resolver
from nora.doctrine.loader import DoctrineStore
from nora.documents.wire import ClearedReaders
from nora.domain.computer import ComputerToolSettings
from nora.domain.computer_leases import ComputerLeases
from nora.domain.identity import room_handle
from nora.domain.lineage import LiveRoom, room_key
from nora.domain.managed import check_unavailable
from nora.domain.models import PersonRef
from nora.domain.social_actions import WriteCap
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    ActInvocation,
    Outcome,
    PassContext,
    PassScope,
    ReadingRoom,
    declare_act,
)
from nora.memory.adapters.tools.wake import WAKE_VERB_NAMES
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.social.app.actions import SocialActionExecutor
from nora.testing import (
    FakeBlobStore,
    FakeBrowserRunner,
    FakeComputerEventStore,
    FakeComputerExportStore,
    FakeComputerSessionStore,
    FakeDocumentStore,
    FakeMediaObjectStore,
    FakeRecordStore,
    FakeRosterSource,
    FakeSandboxRuntime,
)
from nora.testing.social_actions import FakeSocialActionAdapter, InMemoryActStore
from tests.builders import HONG_KONG
from tests.fakes import answering
from tests.unit.test_tool_registry import _deliverer, _FakePersons, _FakeStore

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
UNIT = "classes-unit"
ALICE = "fixture-alice"
BOB = "fixture-bob"
ALICE_DM = str(uuid5(NAMESPACE_DNS, "classes.direct.alice"))
BOB_DM = str(uuid5(NAMESPACE_DNS, "classes.direct.bob"))
SHARED_ALICE = "fixture-shared-alice"
SHARED_BOB = "fixture-shared-bob"

# Baseline offered sets before tool-class derivation, with default (unwired optional subsystems)
# registry on Signal and Discord.
_BEFORE_CALLED_SIGNAL = frozenset({
    "activity_query", "activity_read", "clock_read", "file_fetch", "gif_search", "image_create",
    "location_query", "location_read", "math_run", "media_fetch", "media_search", "member_list",
    "member_search", "member_update", "message_send", "poll_create",
    "place_list", "place_read", "room_list", "route_search", "routine_read", "transcript_read",
    "transcript_search", "version_list", "version_read",
    "web_fetch", "web_search",
}) | {n for n in NATIVE_TOOLS if n in {
    name for name, spec in NATIVE_TOOLS.items()
    if spec.source_tier == "web" and spec.read_only and name not in {"web_search", "web_fetch"}
}}
_BEFORE_CALLED_DISCORD = _BEFORE_CALLED_SIGNAL | MUSIC_TOOLS
_BEFORE_PROACTIVE_DISCORD = (_BEFORE_CALLED_DISCORD - {"member_update"})
_BEFORE_PROACTIVE_SIGNAL = (_BEFORE_CALLED_SIGNAL - {"member_update"})


def _surface_names(
    registry: ToolRegistry, *, platform: str, fire_turn: bool = False,
    dream_adaptor: str = "", engagement: bool = True,
) -> frozenset[str]:
    room = Room(
        platform=platform, conversation_id="g1", roster_source=None, persons=_FakePersons(),
    )
    return registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(), metrics=Metrics(), room=room,
        fire_turn=fire_turn, dream_adaptor=dream_adaptor, engagement=engagement,
    ).admitted


def _wired_registry(
    *, documents: Any = None, unit_for: Any = None, computer_scope_for: Any = None,
) -> ToolRegistry:
    return ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            media=MediaDeps(blob_store=FakeBlobStore()),
            computer=ComputerDeps(
                computer=FakeSandboxRuntime(),
                browser=FakeBrowserRunner(),
                computer_events=FakeComputerEventStore(),
                computer_settings=ComputerToolSettings(),
                computer_sessions=FakeComputerSessionStore(),
                computer_leases=ComputerLeases(),
                computer_exports=FakeComputerExportStore(),
                computer_admission=object(),
                browser_manager=object(),
                computer_scope_for=computer_scope_for,
            ),
            conversation=ConversationDeps(documents=documents),
            runtime=RuntimeDeps(unit_for=unit_for),
        ),
    )


def test_every_tool_declares_a_valid_class_and_omission_fails() -> None:
    """Every catalog tool declares one valid class; omitting or misusing it fails construction."""
    for name, spec in (*NATIVE_TOOLS.items(), *WAKE_VERB_NAMES.items()):
        assert spec.tool_class in TOOL_CLASSES, name
    with pytest.raises(TypeError, match="tool_class"):
        NativeTool(4)  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="unknown tool_class"):
        NativeTool(4, tool_class="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="as_of=True"):
        NativeTool(4, tool_class="workspace", as_of=True)
    with pytest.raises(ValueError, match="reported_to_subject=True"):
        NativeTool(4, tool_class="noticed", reported_to_subject=True)
    for scope in (
        ToolScope(platform="signal", tag_turn=True),
        ToolScope(platform="signal", tag_turn=False, engagement=True),
        ToolScope(platform="signal", dreamer=True, tag_turn=False),
        ToolScope(platform="signal", worker=True, tag_turn=False),
    ):
        assert not scope.admits("unregistered_tool")


def test_reflection_holds_only_look_workspace_and_graph_classes() -> None:
    """Background reflection holds only look, workspace and graph classes, never noticed acts."""
    assert PASS_CLASSES["wake"] == frozenset({"look", "workspace", "graph"})
    forbidden = tools_in_classes("noticed", "shared_work", "delegation", "people", "runtime")
    assert forbidden
    for platform in ("signal", "discord"):
        scope = ToolScope(platform=platform, dreamer=True, tag_turn=False)
        assert not {name for name in forbidden if scope.admits(name)}


def test_offered_tool_names_before_and_after_per_pass_kind() -> None:
    """Called turns are unchanged. Proactive passes lose music and gain the whole workspace."""
    registry = ToolRegistry(zone=HONG_KONG)
    assert _surface_names(registry, platform="signal") == _BEFORE_CALLED_SIGNAL
    assert _surface_names(registry, platform="discord") == _BEFORE_CALLED_DISCORD

    pro_signal = _surface_names(registry, platform="signal", fire_turn=True)
    pro_discord = _surface_names(registry, platform="discord", fire_turn=True)
    assert _BEFORE_PROACTIVE_SIGNAL - pro_signal == frozenset()
    assert pro_signal - _BEFORE_PROACTIVE_SIGNAL == frozenset()
    assert _BEFORE_PROACTIVE_DISCORD - pro_discord == MUSIC_TOOLS
    assert pro_discord - _BEFORE_PROACTIVE_DISCORD == frozenset()

    # The unwired registry above withholds the computer, so the scope itself names the workspace.
    proactive = ToolScope(platform="signal", tag_turn=False, engagement=True)
    assert {n for n in tools_in_classes("workspace") if proactive.admits(n)} == {
        "computer_read", "computer_session_list", "computer_write", "computer_edit",
        "computer_import", "computer_run", "computer_capture", "web_browse",
    }

    # Cancelling stops work a person asked for, so only a called turn holds it.
    assert ToolScope(platform="signal", tag_turn=True).admits("computer_cancel")
    assert not proactive.admits("computer_cancel")

    # Document writes stay off proactive passes even when documents are wired.
    with_docs = ToolRegistry(
                    zone=HONG_KONG,
                    collaborators=ToolCollaborators(conversation=ConversationDeps(documents=object())),
                )
    pro_docs = _surface_names(with_docs, platform="signal", fire_turn=True)
    assert not (pro_docs & tools_in_classes("shared_work"))
    assert "document_read" in pro_docs and "document_list" in pro_docs


@pytest.mark.parametrize(("scope", "withheld"), [
    (ToolScope(platform="discord"), {
        "checkpoint_update", "document_list", "document_revise", "skills", "social_read",
        "tool_load",
    }),
    (ToolScope(platform="discord", tag_turn=False, worker=True), {
        "computer_cancel", "document_list", "document_revise", "draft_create", "graph_commit",
        "graph_dispute", "graph_read", "graph_search", "member_update", "offer_create", "poll_vote",
        "recognition_cancel",
        "social_engage", "social_read",
        "social_relation", "subagent_cancel", "subagent_create", "subagent_list",
        "subagent_read", "video_create",
    }),
    (ToolScope(platform="discord", tag_turn=False, engagement=True), {
        "checkpoint_update", "computer_cancel", "document_publish", "document_revise",
        "document_set_status", "draft_create", "graph_dispute", "member_update", "music_cancel",
        "music_play", "music_read", "music_update", "offer_create", "poll_vote",
        "recognition_cancel", "skills",
        "social_engage", "social_read", "social_relation", "subagent_cancel", "subagent_create",
        "subagent_list", "subagent_read", "tool_load", "video_create",
    }),
], ids=["called", "worker", "proactive, relay and finished job"])
def test_each_engagement_pass_holds_the_whole_catalogue_but_these(
    scope: ToolScope, withheld: set[str],
) -> None:
    """A new tool joins a pass by its class, and this names every tool a pass goes without."""
    assert {name for name in NATIVE_TOOLS if not scope.admits(name)} == withheld


async def test_in_a_replay_every_tool_that_cannot_answer_as_of_then_is_unavailable() -> None:
    """The catalogue decides, so a new tool answers nothing in a replay until it says it can."""
    room = Conversation(
        "signal", frozenset({SHARED_ALICE}), frozenset({ALICE}),
        primary_id=SHARED_ALICE, unit=UNIT,
    )
    policy = Policy((room,), _by_id={("signal", SHARED_ALICE): room})
    source = RegistryToolSource(
        registry=_wired_registry(), store=None,
        persons=Persons({ALICE: PersonRef(ALICE, "Alice")}, {}), metrics=Metrics(),
        scope_rooms=scope_home_rooms(policy),
        rosters={"signal": FakeRosterSource(groups={SHARED_ALICE: (frozenset({ALICE}),)})},
    )
    label = room_handle(room_key("signal", SHARED_ALICE))

    async def _rooms(_unit: str) -> dict[str, Conversation]:
        return {label: room}

    replayed = await WakeLookups(source, _rooms, replaying=True).bind(
        PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT), NOW)
    only_today = [tool for tool in replayed if not NATIVE_TOOLS[tool.tool_name].as_of]
    assert {"web_fetch", "member_list", "computer_run", "web_browse"} <= {
        tool.tool_name for tool in only_today}
    for tool in only_today:
        call = {"toolUseId": "call", "name": tool.tool_name, "input": {"room": label}}
        (event,) = [event async for event in tool.stream(call, {})]
        answer = json.loads(event.tool_result["content"][0]["text"])
        assert answer["status"] == "unavailable", tool.tool_name


def _cleared(policy: Policy, persons: Persons) -> ClearedReaders:
    access = IdentityAccess.for_files(persons, policy)

    async def who_is_there(platform: str, room: str) -> LiveRoom:
        held = policy.conversation(platform, room)
        return LiveRoom(held.persons or frozenset() if held is not None else frozenset())

    return ClearedReaders(access, LineagePolicy.from_policy(policy, access=access),
                          who_is_there=who_is_there)


async def _two_people_with_documents() -> SimpleNamespace:
    """Two people, each with a private room and a shared room, and one document in every room."""
    people = {ALICE: PersonRef(ALICE, "Alice"), BOB: PersonRef(BOB, "Bob")}
    rooms = (
        Conversation("signal", frozenset({ALICE_DM}), frozenset({ALICE}),
                     primary_id=ALICE_DM, unit=UNIT),
        Conversation("signal", frozenset({BOB_DM}), frozenset({BOB}),
                     primary_id=BOB_DM, unit=UNIT),
        Conversation("signal", frozenset({SHARED_ALICE}), frozenset({ALICE}),
                     primary_id=SHARED_ALICE, unit=UNIT),
        Conversation("signal", frozenset({SHARED_BOB}), frozenset({BOB}),
                     primary_id=SHARED_BOB, unit=UNIT),
    )
    policy = Policy(
        rooms, _by_id={("signal", r.primary_id): r for r in rooms},
        dm_persons=frozenset({ALICE, BOB}), _primary=UNIT,
    )
    persons = Persons(people, {("signal", ALICE_DM): ALICE, ("signal", BOB_DM): BOB})

    doc_store = FakeDocumentStore()

    doc_service = DocumentService(
        store=doc_store, records=FakeRecordStore(), media=FakeMediaObjectStore(), media_window=20,
        room_ids=lambda p, c: policy.conversation(p, c).ids if policy.conversation(p, c) else {c},
        is_person=answering(lambda pid: pid in people),
        readers=_cleared(policy, persons),
        now_ms=lambda: int(NOW.timestamp() * 1000) - 1000,
    )

    def _spec(title: str) -> dict[str, Any]:
        return {
            "version": 1,
            "root": {
                "type": "Page",
                "props": {"title": title},
                "children": [{
                    "type": "Section",
                    "props": {"title": "Notes"},
                    "children": [{"type": "Markdown", "props": {"text": f"Body of {title}"}}],
                }],
            },
        }

    async def _publish(room_id: str, person_id: str, title: str) -> Any:
        published = await doc_service.publish(
            platform="signal", conversation_id=room_id, person_id=person_id, raw=_spec(title),
            written_by="tag:1",
        )
        assert published.status == "ok"
        return published.document_id

    return SimpleNamespace(
        policy=policy, persons=persons, rooms=rooms, service=doc_service,
        own=await _publish(ALICE_DM, ALICE, "Alice DM"),
        shared=await _publish(SHARED_ALICE, ALICE, "Alice Shared"),
        bob_shared=await _publish(SHARED_BOB, BOB, "Bob Shared"),
        bob_dm=await _publish(BOB_DM, BOB, "Bob DM"),
    )


async def test_direct_room_reflection_reads_own_and_permitted_docs_never_others_or_computer(
) -> None:
    """Direct wake reads own and permitted unit docs, gets web looks, no computer or reported."""
    world = await _two_people_with_documents()
    policy, persons = world.policy, world.persons
    access = IdentityAccess(file_persons=persons, file_policy=policy)
    registry = _wired_registry(documents=world.service)
    source = RegistryToolSource(
        registry=registry, store=FakeRecordStore(), persons=persons, metrics=Metrics(),
        access=access, scope_rooms=scope_home_rooms(policy),
        rosters={"signal": FakeRosterSource(groups={ALICE_DM: (frozenset({ALICE}),)})},
    )
    floor = _floor(policy, persons)
    current = floor

    async def may_read(scope: PassScope, label: str | None) -> bool:
        return await current.may_read(scope, label)

    lookups = WakeLookups(
        source, floor.shared_rooms, documents=world.service, direct_rooms=floor.direct_rooms,
        may_read=may_read,
    )
    scope = PassScope(ReadingRoom("signal", ALICE_DM), UNIT)
    bound = {tool.tool_name: tool for tool in await lookups.bind(scope, NOW)}

    reported = {name for name, spec in NATIVE_TOOLS.items() if spec.reported_to_subject}
    assert {"web_search", "web_fetch", "document_read"} <= set(bound)
    assert not (set(bound) & tools_in_classes("workspace"))
    assert not (set(bound) & reported)

    async def _call_doc(doc_id: Any, room_id: str) -> dict[str, Any]:
        tool = bound["document_read"]
        tool_use = {
            "toolUseId": "t1", "name": "document_read",
            "input": {"document_id": str(doc_id), "room": room_handle(room_key("signal", room_id))},
        }
        events = [event async for event in tool.stream(tool_use, {})]
        result = events[-1].get("toolResult") or events[-1]["tool_result"]
        return json.loads(result["content"][0]["text"])

    own_res = await _call_doc(world.own, ALICE_DM)
    assert own_res["status"] == "ok" and "Alice DM" in own_res["text"]

    shared_res = await _call_doc(world.shared, SHARED_ALICE)
    assert shared_res["status"] == "ok" and "Alice Shared" in shared_res["text"]

    bob_shared_res = await _call_doc(world.bob_shared, SHARED_BOB)
    assert bob_shared_res["status"] == "refused"

    bob_dm_res = await _call_doc(world.bob_dm, BOB_DM)
    assert bob_dm_res["status"] == "refused"

    # Cross-room doc ID passed to Alice's room answers nothing_found.
    leak_attempt = await _call_doc(world.bob_dm, ALICE_DM)
    assert leak_attempt["status"] == "nothing_found"

    # Leaving the shared room midway stops its documents and nothing else.
    left = tuple(
        replace(r, persons=frozenset({BOB})) if r.primary_id == SHARED_ALICE else r
        for r in world.rooms
    )
    current = _floor(Policy(
        left, _by_id={("signal", r.primary_id): r for r in left},
        dm_persons=frozenset({ALICE}), _primary=UNIT,
    ), persons)
    assert (await _call_doc(world.shared, SHARED_ALICE))["status"] == "refused"
    assert (await _call_doc(world.own, ALICE_DM))["status"] == "ok"

    async def _clock() -> str:
        use = {"toolUseId": "t2", "name": "clock_read", "input": {}}
        events = [event async for event in bound["clock_read"].stream(use, {})]
        result = events[-1].get("toolResult") or events[-1]["tool_result"]
        return result["content"][0]["text"]

    # Losing the private-conversation grant midway stops every look, documents included.
    assert '"status"' not in await _clock()
    current = _floor(replace(policy, dm_persons=frozenset({BOB})), persons)
    assert '"status": "refused"' in await _clock()
    assert (await _call_doc(world.own, ALICE_DM))["status"] == "refused"

    async def broken(_scope: PassScope, _label: str | None) -> bool:
        raise RuntimeError("access backend down")

    current = SimpleNamespace(may_read=broken)
    assert '"status": "unavailable"' in await _clock()


def _floor(policy: Policy, persons: Persons) -> WakeRoomFloor:
    access = IdentityAccess(file_persons=persons, file_policy=policy)
    return WakeRoomFloor(
        policy, access,
        lambda p, cid: Room(platform=p, conversation_id=cid, roster_source=None, access=access),
        None, None, None, None, lambda _text: None,  # type: ignore[arg-type]
        display_name="Nora", language=None, record_chars=4000, prompt_window=20,
    )


@pytest.mark.parametrize(("listed", "granted", "readable"), [
    (ALICE, ALICE, True), (BOB, ALICE, False), (ALICE, BOB, False),
])
async def test_a_direct_rooms_reflection_needs_its_holder_listed_and_granted_direct(
    listed: str, granted: str, readable: bool,
) -> None:
    """A room that still lists its holder gives nothing once their direct grant is gone."""
    persons = Persons({ALICE: PersonRef(ALICE, "Alice")}, {("signal", ALICE_DM): ALICE})
    room = Conversation(
        "signal", frozenset({ALICE_DM}), frozenset({listed}), primary_id=ALICE_DM, unit=UNIT,
    )
    policy = Policy(
        (room,), _by_id={("signal", ALICE_DM): room},
        dm_persons=frozenset({granted}), _primary=UNIT,
    )
    found, documents = await _floor(policy, persons).direct_rooms(
        PassScope(ReadingRoom("signal", ALICE_DM), UNIT),
    )
    assert (found is not None, bool(documents)) == (readable, readable)


async def test_an_access_check_that_cannot_answer_is_unavailable_and_never_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _two_people_with_documents()
    floor = _floor(world.policy, world.persons)
    source = RegistryToolSource(
        registry=_wired_registry(), store=FakeRecordStore(), persons=world.persons,
        metrics=Metrics(), scope_rooms=scope_home_rooms(world.policy),
        rosters={"signal": FakeRosterSource(groups={ALICE_DM: (frozenset({ALICE}),)})},
    )
    bound = await WakeLookups(
        source, floor.shared_rooms, direct_rooms=floor.direct_rooms, may_read=floor.may_read,
    ).bind(PassScope(ReadingRoom("signal", ALICE_DM), UNIT), NOW)
    clock = next(tool for tool in bound if tool.tool_name == "clock_read")

    async def _no_answer(**_question: Any) -> Any:
        return check_unavailable("authority down")

    monkeypatch.setattr(floor._access, "check", _no_answer)
    use = {"toolUseId": "t1", "name": "clock_read", "input": {}}
    events = [event async for event in clock.stream(use, {})]
    result = events[-1].get("toolResult") or events[-1]["tool_result"]
    assert json.loads(result["content"][0]["text"])["status"] == "unavailable"


@pytest.mark.parametrize("scoped", [True, False], ids=["scoped computers", "one shared computer"])
@pytest.mark.parametrize(("holders", "conversation", "listed"), [
    (frozenset({ALICE}), "private", True),
    (frozenset({ALICE, BOB}), "private", False),
    (None, "private", False),
    (frozenset({ALICE, BOB}), "shared", True),
])
async def test_the_summary_offers_a_file_only_where_the_room_has_a_computer(
    holders: frozenset[str] | None, conversation: str, listed: bool, scoped: bool,
) -> None:
    """A private room with several holders has no computer, and on one shared computer none has."""
    room = Conversation(
        "signal", frozenset({ALICE_DM}), holders, primary_id=ALICE_DM, unit=UNIT, proactive=True,
    )
    policy = Policy((room,), _by_id={("signal", ALICE_DM): room}, _primary=UNIT)
    source = RegistryToolSource(
        registry=_wired_registry(
            unit_for=lambda _platform, _room: UNIT,
            computer_scope_for=_computer_scope_resolver(
                policy, None, IdentityAccess.for_files(Persons({}, {}), policy),
            ) if scoped else None,
        ),
        store=None, persons=None, metrics=Metrics(),
    )

    async def _rooms(_unit: str) -> dict[str, Conversation]:
        return {"room": room}

    async def _direct(_scope: PassScope) -> tuple[Conversation, dict[str, Conversation]]:
        return room, {}

    reading = (ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
               if conversation == "shared" else ReadingRoom("signal", ALICE_DM))
    summary = await WakeLookups(source, _rooms, direct_rooms=_direct).proactive_summary(
        PassScope(reading, UNIT), NOW,
    )
    assert "message_send" in summary
    assert ("computer_export" in summary) is (listed and (scoped or conversation == "shared"))


async def test_wake_proactive_summary_drops_unpermitted_and_spent_tools() -> None:
    """No doctrine capability section; wake lists proactive acts after permits and budgets."""
    doctrine = DoctrineStore(
        Path("nora/doctrine"), canary="C", strict=True, metrics=Metrics(),
    ).get()
    assert [s.name for s in doctrine.sections] == [
        "identity", "voice", "conduct", "constraints", "room-constraints",
    ]

    envelope = ActEnvelope(InMemoryActStore(clock=lambda: NOW))
    executor = SocialActionExecutor(
        zone=HONG_KONG,
        adapters={"instagram": FakeSocialActionAdapter(write_caps=frozenset({WriteCap.LIKE}))},
        subjects=None, accounts=None, envelope=envelope, signing_secret=b"test-secret",
        enabled_tiers={"instagram": frozenset({1})},
        proactive_like_enabled=True, proactive_like_daily_budget=1,
        permitted_rooms=frozenset({"room-1", "room-2", "room-4"}),
        permitted_callers=frozenset({ALICE}), clock=lambda: NOW,
    )
    registry = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(
                    media=MediaDeps(image_generator=object()),
                    computer=ComputerDeps(computer=FakeSandboxRuntime()),
                    social_web=SocialWebDeps(social_actions=executor),
                    conversation=ConversationDeps(documents=object()),
                ),
            )
    source = RegistryToolSource(
        registry=registry, store=None, persons=None, metrics=Metrics(),
    )
    six_rooms = {
        room_handle(room_key(platform, cid)): Conversation(
            platform, frozenset({cid}), frozenset({ALICE}),
            primary_id=cid, unit=UNIT, proactive=proactive,
        )
        for platform, cid, proactive in (
            ("signal", "room-1", True),
            ("discord", "room-2", True),
            ("signal", "room-3", True),
            ("signal", "room-4", False),
            ("discord", "room-5", True),
            ("signal", "room-6", True),
        )
    }

    async def _rooms(_unit: str) -> dict[str, Conversation]:
        return six_rooms

    lookups = WakeLookups(source, _rooms)
    scope = PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT)

    before_spend = await lookups.proactive_summary(scope, NOW)
    lines = dict(line[2:].split(": ", 1) for line in before_spend.splitlines()[1:])
    r1 = room_handle(room_key("signal", "room-1"))
    r2 = room_handle(room_key("discord", "room-2"))
    r3 = room_handle(room_key("signal", "room-3"))
    r4 = room_handle(room_key("signal", "room-4"))

    assert "social_engage" in lines[r1]
    assert "social_engage" in lines[r2]
    assert "social_engage" not in lines[r3]  # not in permitted_rooms
    assert lines[r4] == "none"  # permitted, but proactive=False
    assert "music_" not in before_spend
    assert "document_publish" not in before_spend and "document_revise" not in before_spend

    # Measure token size for a 6-room unit and keep it compact.
    enc = tiktoken.get_encoding("cl100k_base")
    assert len(enc.encode(before_spend)) < 200

    # Spend the daily proactive budget (1 of 1) and verify social_engage drops everywhere.
    spent_act = declare_act(
        "social.action", "instagram:post:1", event="p1",
        authority=ActAuthority(
            UNIT, None, "int-1", "signal:room-1",
            PassContext(UNIT, "signal:room-1", False, "proactive", "engagement", "p1", "", "", "",
                        "", "", "", "", ""),
        ),
        from_pass=False,
    )
    await envelope.invoke(spent_act, lambda _key: _done())

    after_spend = await lookups.proactive_summary(scope, NOW)
    assert "social_engage" not in after_spend
    assert "message_send" in after_spend
    # A replay of the minutes before still had the allowance, whatever the copy holds by now.
    assert await lookups.proactive_summary(scope, NOW - timedelta(minutes=1)) == before_spend


async def _done() -> ActInvocation[None]:
    return ActInvocation(None, Outcome("done", {"verb": "like"}))
