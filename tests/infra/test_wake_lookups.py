"""A reflection holds every lookup and her own computer, and nothing a person sees."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import tools_in_classes
from nora.agent.dreamer import RegistryToolSource
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    MediaDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
)
from nora.app.composition_readers import scope_home_rooms
from nora.app.computer_delivery import deliver_computer_task
from nora.app.computer_queue import ComputerAdmission
from nora.app.computer_task_acts import ComputerTaskActs
from nora.app.plugins import canned_plugin_tools
from nora.app.wake_lookups import WakeLookups
from nora.domain.computer import ComputerToolSettings, computer_unit_scope
from nora.domain.computer_leases import ComputerLeases
from nora.domain.identity import room_handle
from nora.domain.social_actions import WriteCap
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.memory import ActEnvelope, PassScope, ReadingRoom, WakeClosed, wire
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.social.app.actions import SocialActionExecutor
from nora.testing import (
    FakeBlobStore,
    FakeBrowserRunner,
    FakeComputeJobStore,
    FakeComputerEventStore,
    FakeComputerExportStore,
    FakeComputerSessionStore,
    FakeComputerTaskStore,
    FakeRosterSource,
    FakeSandboxRuntime,
    FakeSocialActionAdapter,
)
from nora.testing.scripted_agent import ScriptedTurn
from tests.builders import HONG_KONG
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import DM, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner

FIRST, SECOND = room_handle(f"signal:{OTHER_ROOM}"), room_handle(f"signal:{ROOM}")
#: What a reflection must never hold: each of these reaches a person, starts another
#: worker or changes something people use.
SEEN_BY_PEOPLE = frozenset({
    "message_send", "image_create", "video_create", "document_publish", "document_revise",
    "document_set_status", "music_play", "music_cancel", "music_update", "member_update",
    "recognition_cancel",
    "computer_export", "subagent_create", "subagent_cancel",
})


class Rig:
    """The real registry over a fake computer whose tasks are recorded as acts in SQL."""

    def __init__(self, scenario):
        registration = SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons),
            RuntimeRevisions({}, scenario.policy, scenario.persons),
        )
        self.registration = registration
        self.tasks = FakeComputerTaskStore()
        self.runtime = FakeSandboxRuntime()
        self.admission = ComputerAdmission(
            tasks=self.tasks, clock=lambda: NOW,
            reconcile=lambda scope: asyncio.sleep(0, "quiet"),
            acts=ComputerTaskActs(
                wire.act_envelope(scenario.engine, registration),
                registration.scope,
            ),
        )
        self.source = RegistryToolSource(
            registry=ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(
                    media=MediaDeps(
                        blob_store=FakeBlobStore(),
                        image_generator=SimpleNamespace(max_reference_images=0),
                    ),
                    computer=ComputerDeps(
                        computer=self.runtime,
                        computer_events=FakeComputerEventStore(),
                        computer_settings=ComputerToolSettings(),
                        computer_sessions=FakeComputerSessionStore(),
                        computer_leases=ComputerLeases(),
                        computer_exports=FakeComputerExportStore(),
                        browser=FakeBrowserRunner(),
                        computer_admission=self.admission,
                        browser_manager=object(),
                        computer_scope_for=lambda *args, **kwargs: computer_unit_scope(UNIT),
                        artifact_link_base="https://portal.test/",
                    ),
                    social_web=SocialWebDeps(
                        social_items=object(),
                        social_actions=SocialActionExecutor(
                            zone=HONG_KONG,
                            adapters={
                                "instagram": FakeSocialActionAdapter(
                                    write_caps=frozenset({WriteCap.LIKE})
                                )
                            },
                            subjects=None,
                            accounts=None,
                            envelope=wire.act_envelope(scenario.engine, registration),
                            signing_secret=b"generated-secret",
                            enabled_tiers={"instagram": frozenset({1})},
                            proactive_like_enabled=True,
                            permitted_rooms=frozenset({ROOM, OTHER_ROOM}),
                            clock=lambda: NOW,
                        ),
                    ),
                    conversation=ConversationDeps(observations=object()),
                    runtime=RuntimeDeps(unit_for=lambda platform, cid: UNIT),
                ),
                plugins=canned_plugin_tools(None),
            ),
            store=None,
            persons=scenario.persons,
            metrics=Metrics(),
            scope_rooms=scope_home_rooms(scenario.policy),
            rosters={
                "signal": FakeRosterSource(
                    groups={
                        ROOM: (frozenset({PERSON}),),
                        OTHER_ROOM: (frozenset({OTHER}), frozenset({"generated-guest"})),
                    }
                )
            },
        )


def results(model) -> list[dict]:
    """Return every tool result the model was handed, parsed."""
    return [
        json.loads(part["text"]) for message in model.seen[-1]
        for block in message["content"] if "toolResult" in block
        for part in block["toolResult"]["content"] if "text" in part
    ]


async def bound(scenario, scope: PassScope, *, replaying: bool = False) -> dict[str, dict]:
    rooms = {room_handle(f"signal:{room.primary_id}"): room
             for room in scenario.policy.rooms() if room.primary_id in (ROOM, OTHER_ROOM)}
    dm = scenario.policy.conversation("signal", DM)
    direct_doc_rooms = {
        room_handle(f"signal:{DM}"): dm,
        room_handle(f"signal:{OTHER_ROOM}"): scenario.policy.conversation("signal", OTHER_ROOM),
    }

    async def _direct(_scope: PassScope):
        return dm, direct_doc_rooms

    tools = await WakeLookups(
        Rig(scenario).source, lambda unit: asyncio.sleep(0, dict(sorted(rooms.items()))),
        documents=object(), replaying=replaying, direct_rooms=_direct,
        may_read=lambda _scope, _label: asyncio.sleep(0, True),
    ).bind(scope, NOW)
    names = [tool.tool_name for tool in tools]
    assert len(names) == len(set(names))
    return {tool.tool_name: tool.tool_spec["inputSchema"]["json"] for tool in tools}


async def test_a_unit_reflection_holds_every_lookup_and_her_private_tools(scenario):
    tools = await bound(scenario, PassScope(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT,
    ))
    unwired = ToolRegistry(zone=HONG_KONG).withheld_tools() - {
        name for name in NATIVE_TOOLS if name.startswith("computer_")} - {"web_browse"}
    expected = {
        name for name, spec in NATIVE_TOOLS.items()
        if spec.tool_class in {"look", "workspace"} and not spec.reported_to_subject
    } - {"document_list", "music_read"} - unwired
    assert tools.keys() >= expected
    assert {"web_search", "web_fetch", "computer_run", "web_browse", "document_read"} <= set(tools)
    assert not tools.keys() & SEEN_BY_PEOPLE

    assert "room" not in tools["web_search"]["properties"]
    for name in ("member_list", "transcript_read", "document_read"):
        assert tools[name]["properties"]["room"]["enum"] == sorted((FIRST, SECOND))
        assert tools[name]["required"].count("room") == 1


@pytest.mark.parametrize("scope", [
    PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT),
    PassScope(ReadingRoom("signal", DM), UNIT),
], ids=["unit", "direct room"])
async def test_a_replayed_reflection_is_offered_the_tools_of_a_live_one(scenario, scope):
    live = await bound(scenario, scope)
    assert {"web_search", "web_fetch", "document_read", "poll_read", "social_read",
            "weather_read"} <= live.keys()
    assert await bound(scenario, scope, replaying=True) == live


async def test_a_direct_rooms_reflection_holds_only_scoped_looks_and_no_workspace(scenario):
    tools = await bound(scenario, PassScope(ReadingRoom("signal", DM), UNIT))
    reported = {name for name, spec in NATIVE_TOOLS.items() if spec.reported_to_subject}
    assert {"web_search", "web_fetch", "document_read"} <= set(tools)
    assert not tools.keys() & tools_in_classes("workspace")
    assert not tools.keys() & reported
    assert not tools.keys() & SEEN_BY_PEOPLE
    assert tools["document_read"]["properties"]["room"]["enum"] == sorted((
        room_handle(f"signal:{DM}"), FIRST,
    ))


async def test_a_room_lookup_answers_from_the_room_it_names(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([ScriptedTurn(tool_calls=[
        ("member_list", {"room": SECOND}), ("member_list", {"room": FIRST}),
        ("member_list", {"room": "elsewhere"}), ("member_list", {}),
    ])])
    assert await runner(scenario, model, turns=8, lookup_source=Rig(scenario).source).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    second, first, unknown, missing = results(model)
    assert second["status"] == first["status"] == "ok"
    assert second != first
    assert unknown["status"] == missing["status"] == "refused"
    assert SECOND in missing["note"]
    assert ROOM not in missing["note"] and OTHER_ROOM not in missing["note"]


async def test_the_catalogue_lists_what_she_must_load_first(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([])
    assert await runner(scenario, model, lookup_source=Rig(scenario).source).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    assert model.tools == wire.WAKE_TOOLS | {"tool_load"}
    catalogue = model.prompt().split("<tool_catalogue", 1)[1]
    assert "* graph_search" in catalogue
    assert "- web_search" in catalogue and "- computer_run" in catalogue
    assert "Proactive acts per room:" in catalogue
    assert f'<rm id="{SECOND}"' in model.prompt()


async def test_a_replayed_wake_reads_the_tool_catalogue_a_live_one_reads(scenario):
    await scenario.item("claimed-row")
    rooms = tuple(replace(room, proactive=True) for room in scenario.policy.rooms())
    scenario.policy = Policy(rooms, _by_id={
        (room.platform, id_): room for room in rooms for id_ in room.ids})

    async def catalogue(*, replaying: bool) -> str:
        model = WakeModel([])
        assert isinstance(await runner(
            scenario, model, lookup_source=Rig(scenario).source, replaying=replaying,
        ).run(claim(observation("claimed-row"))), WakeClosed)
        return model.prompt().split("<tool_catalogue", 1)[1].split("</tool_catalogue>")[0]

    live = await catalogue(replaying=False)
    acts = live.split("Proactive acts per room:")[1]
    assert "- web_search" in live and "social_engage" in acts and "image_create" in acts
    assert await catalogue(replaying=True) == live


async def test_a_replayed_wake_gets_nothing_of_today_and_does_nothing_outside_the_copy(scenario):
    await scenario.item("claimed-row")
    rig = Rig(scenario)
    calls = [
        ("web_search", {"query": "venue"}), ("member_list", {"room": FIRST}),
        ("computer_write", {"path": "note.txt", "content": "generated"}),
    ]
    model = WakeModel([ScriptedTurn(tool_calls=calls)])
    acts = wire.act_envelope(scenario.engine, rig.registration)
    assert isinstance(await runner(
        scenario, model, turns=8, lookup_source=rig.source, acts=acts, replaying=True,
    ).run(claim(observation("claimed-row"))), WakeClosed)
    assert [answer["status"] for answer in results(model)] == ["unavailable"] * 3
    assert rig.tasks.rows == {}


async def test_a_computer_result_comes_back_to_the_pass_and_to_no_room(scenario):
    await scenario.item("claimed-row")
    rig = Rig(scenario)
    model = WakeModel([ScriptedTurn(tool_calls=[
        ("computer_write", {"path": "note.txt", "content": "generated"}),
    ])])
    assert await runner(scenario, model, turns=8, lookup_source=rig.source).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    assert [r["status"] for r in results(model)] == ["ok"]
    (task,) = rig.tasks.rows.values()
    assert task.origin["actor"] == "dreamer:cognition"
    # Even a result the pass never collected is settled without telling a room.
    rig.tasks.rows[task.id] = owed = replace(task, delivered_at=None)
    await deliver_computer_task(
        owed, jobs=FakeComputeJobStore(), tasks=rig.tasks, clock=lambda: NOW,
    )
    assert rig.tasks.rows[task.id].delivered_at is not None
    assert rig.tasks.filed_jobs == []


async def test_a_busy_computer_is_reported_and_leaves_nothing_queued(scenario, monkeypatch):
    monkeypatch.setattr("nora.agent.computer_ctx.LIVE_WAIT_SECONDS", 0.0)
    await scenario.item("claimed-row")
    rig = Rig(scenario)
    held = await rig.admission.submit(
        scope=computer_unit_scope(UNIT), kind="native", payload={}, origin={"actor": "tag"},
    )
    assert held.granted
    model = WakeModel([ScriptedTurn(tool_calls=[("computer_run", {"command": "true"})])])
    assert await runner(scenario, model, turns=8, lookup_source=rig.source).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    (answer,) = results(model)
    assert answer["status"] == "unavailable" and "busy" in answer["note"]
    assert [task.status for task in rig.tasks.rows.values() if task.id != held.task.id] == [
        "cancelled",
    ]


@pytest.mark.parametrize("name", sorted(tools_in_classes("workspace")))
def test_a_workspace_tool_is_a_real_tool(name):
    assert name in NATIVE_TOOLS and NATIVE_TOOLS[name].tool_class == "workspace"


@pytest.mark.parametrize(("call", "unwritable", "deeds"), [
    (("member_list", {"room": FIRST}), (), [(False,)]),
    (("graph_search", {"exact_terms": ["venue"]}), (), []),
    (("member_list", {"room": FIRST}), ("record_tool",), [(True,)]),
    (("member_list", {"room": FIRST}), ("record_tool", "record_lost_tool"), [(True,)]),
])
async def test_a_wake_leaves_a_deed_only_when_it_worked_outside_the_graph(
    scenario, monkeypatch, call, unwritable, deeds,
):
    async def refuse(*_args, **_kwargs):
        raise RuntimeError("write failed")

    for name in unwritable:
        monkeypatch.setattr(ActEnvelope, name, refuse)
    await scenario.item("claimed-row")
    rig = Rig(scenario)
    model = WakeModel([ScriptedTurn(tool_calls=[call])])
    acts = wire.act_envelope(scenario.engine, rig.registration)
    assert await runner(scenario, model, lookup_source=rig.source, acts=acts).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    async with scenario.engine.connect() as conn:
        rows = (await conn.execute(
            sa.select(GRAPH_DEED.c.incomplete).where(GRAPH_DEED.c.occasion == "wake"),
        )).all()
    assert [tuple(row) for row in rows] == deeds
