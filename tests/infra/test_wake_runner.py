"""Run the wake with a scripted model, scoped Postgres rows and its real tools."""

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import AsyncIterable, Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.dreamer import AdaptorBudget
from nora.agent.factory import RetryPolicy
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.whereis import circles_from_persons
from nora.app.cognition_agent_runner import DreamerAgentRunner
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_lookups import WakeLookups
from nora.app.wake_pass import WakePassRunner
from nora.app.wake_poller import WakePoller
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import room_handle
from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.domain.models import EditTarget, NormalizedMessage, Touch
from nora.domain.ports import AdapterHealth
from nora.domain.prompt import evidence_time
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    MEDIA_ITEM,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGES,
)
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.written_language import SqlWrittenLanguage
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import WakeClaim, WakeClosed, wire
from nora.memory.app.act_scope import pass_shown
from nora.obs.metrics import Metrics
from nora.policy import Conversation, Policy
from nora.testing import FakeMediaObjectStore
from nora.testing.records import FakeRosterSource
from nora.testing.scripted_agent import ScriptedTurn
from tests.builders import HONG_KONG
from tests.fakes import dreamer_runtime_for
from tests.fixtures.dreamer_calls import _ScriptedModel
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN, claim_store, stimulus
from tests.infra.test_wake_pass import tick


class WakeModel(_ScriptedModel):
    def __init__(self, turns: list[ScriptedTurn], observe: Callable[[], None] | None = None):
        calls = [call for turn in turns for call in turn.tool_calls]
        super().__init__([name for name, _ in calls] + [None],
                         inputs=[json.dumps(arguments) for _, arguments in calls])
        self.observe = observe
        self.tools: set[str] = set()
        self.system = ""

    def create(self):
        return self

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        if self.observe is not None:
            self.observe()
        self.tools = {spec["name"] for spec in args[1] or ()}
        self.system = args[2]
        async for event in super().stream(*args, **kwargs):
            yield event

    def prompt(self) -> str:
        return self.seen[0][0]["content"][0]["text"]


def runner(
    scenario, model, *, turns=4, offered=wire.WAKE_TOOLS, admission=None,
    rooms=None, prompt_window=20, media_join=None, roster=None, tagger=None, transcripts=None,
    lookup_source=None, replaying=False, adapters=None, positions=None, acts=None,
    access=None,
):
    access = access or IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles_from_persons(scenario.persons),
    )
    metrics = Metrics()
    roster = roster or FakeRosterSource(groups={
        ROOM: (frozenset({PERSON}),),
        OTHER_ROOM: (frozenset({OTHER}),),
    })

    def room_for(platform, id_):
        return Room(platform=platform, conversation_id=id_, roster_source=roster, access=access,
                    tagger=tagger if id_ == OTHER_ROOM else None)

    revisions = RuntimeRevisions({}, scenario.policy, scenario.persons)
    records = SqlRecordStore(scenario.engine)
    floor = WakeRoomFloor(
        scenario.policy, access, room_for, transcripts or SqlTranscriptHistory(scenario.engine),
        records,
        PresenceReader(policy=scenario.policy, adapters=adapters or {},
                       rosters={"signal": roster}), None,
        lambda text: "fixture-secret" if "fixture-secret" in text else None,
        display_name="Nora", language=SqlWrittenLanguage(scenario.engine, "yue-Hant-HK"),
        record_chars=4000, prompt_window=prompt_window, media_join=media_join,
        positions=positions,
    )
    instructions = DreamerInstructions(Path("nora/prompts/reflection"), metrics=metrics)
    surface = wire.WakeToolSurface(
        admission or service(scenario, slots(scenario)),
        wire.graph_read_tools(scenario.engine, access, lineage, None, None, zone=HONG_KONG),
        room_for, metrics, content_checks=False, offered=offered,
        allowed_operations=wire.WAKE_OPERATIONS,
    )
    runtime = dreamer_runtime_for(
        models=model, metrics=metrics,
        retry=RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0),
    )
    return WakePassRunner(
        rooms=rooms if rooms is not None else floor,
        assembler=wire.pass_assembler(scenario.engine, access, lineage, None, None, zone=HONG_KONG),
        surface=surface, agent=DreamerAgentRunner(
            runtime=runtime, metrics=metrics, bound_tool_arguments=True,
        ),
        instructions=instructions, budget=AdaptorBudget(turns, 5000, 1000, 30.0),
        model="scripted", revisions=revisions.current,
        clock=lambda: NOW.astimezone(HONG_KONG),  # production injects the reader's zone
        lookups=(WakeLookups(lookup_source, floor.shared_rooms, direct_rooms=floor.direct_rooms,
                             may_read=floor.may_read, replaying=replaying)
                 if lookup_source is not None else None),
        replaying=replaying, acts=acts,
    )


def claim(*stimuli: GraphStimulus) -> WakeClaim:
    return WakeClaim(GROUP, stimuli, NOW, "settled")


def observation(id_: str) -> GraphStimulus:
    return GraphStimulus(UNIT, "new_item", id_, AT, "messages", ROOM, PERSON)


def _block(prompt: str, name: str) -> str:
    return prompt.split(f"<{name}", 1)[1].split(f"</{name}>", 1)[0]


async def _stored_message(scenario, graph_id, body, *, at=AT, **fields):
    await scenario.item(graph_id, body, at=at, created_at=at.isoformat(), **fields)


async def test_a_wake_shows_each_claimed_message_once(scenario):
    early = AT - timedelta(minutes=2)
    late = AT + timedelta(minutes=1)
    first_id = "12a" + "0" * 61
    await _stored_message(scenario, "earlier-context", "We still need a venue.", at=early)
    await _stored_message(scenario, first_id, "I reserved Cedar Hall.", at=early)
    await _stored_message(scenario, "nora-context", "Thanks for booking.", is_nora=1)
    await _stored_message(scenario, "unclaimed-context", "I will bring the projector.")
    await _stored_message(scenario, "b" * 64, "The doors open at six.", at=late)
    model = WakeModel([ScriptedTurn(tool_calls=[
        ("graph_commit", {"operations": [opening(citations=["12a"])]}),
    ])])
    later_claim = replace(observation("b" * 64), kind="strong_cue", eligible_at=late)
    assert await runner(scenario, model).run(
        WakeClaim(GROUP, (observation(first_id), later_claim), late, "settled"),
    ) == WakeClosed()

    for raw in ('{"', "is_nora", "sender_name", "exposure=internal", "distance=0", "edges="):
        assert raw not in model.prompt()
    agenda = _block(model.prompt(), "changes").partition(">")[2].strip()
    assert agenda == (
        "The transcript has 2 new messages with a citation handle."
        " Your delivered messages also carry one."
    )
    transcript = _block(model.prompt(), "transcript")
    assert "cite = record ID" in transcript
    assert "n = number for replies" in transcript
    assert transcript.count(' cite="') == 2
    assert dict(re.findall(r'<m [^>]* cite="([^"]+)"[^>]*>([^<]+)</m>',
                           transcript)) == {
        "12a": "I reserved Cedar Hall.", "b": "The doors open at six.",
    }
    for text in ("We still need a venue.", "Thanks for booking.", "I will bring the projector."):
        assert any(
            text in line and ' cite="' not in line
            for line in transcript.splitlines()[1:]
        )
    assert 'source_id="' not in transcript
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id == first_id,
        )) == first_id


@pytest.mark.parametrize("kind", [
    "attachment", "reaction", "edit", "screened", "screened_after_join",
    "other_stimulus_on_same_message",
])
async def test_a_claim_the_transcript_cannot_show_stays_in_the_agenda(scenario, kind):
    guide = "fixture-visible"
    await _stored_message(scenario, guide, "Generated visible message")
    base = observation(guide)
    target = f"fixture-{kind}"
    target_stimulus = replace(base, graph_id=target)
    media_join = None
    if kind == "attachment":
        async with scenario.engine.begin() as conn:
            message = await visual_message(conn, "fixture-photo", at=AT, stimulus=None)
            await write_media_items(conn, message, (blob("fixture-photo"),))
            (target,) = (await conn.scalars(sa.select(MEDIA_ITEM.c.graph_id))).all()
        target_stimulus = replace(target_stimulus, graph_id=target, source="media_item")
    elif kind in ("edit", "reaction"):
        records = SqlRecordStore(scenario.engine, registration=SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons),
            RuntimeRevisions({}, scenario.policy, scenario.persons),
        ))
        change = NormalizedMessage(
            "signal", ROOM, "group", PERSON, None, int(AT.timestamp() * 1000),
            "Generated edit", {},
        )
        async with scenario.engine.connect() as conn:
            message_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
                MESSAGES.c.graph_id == guide,
            ))
        if kind == "edit":
            await records.append_edit(message_id=message_id, message=change)
        else:
            await records.append_reaction(
                message_id=message_id, message=replace(
                    change,
                    touch=Touch("reaction", EditTarget(sent_ts=change.timestamp), emoji="👍"),
                ),
                person_id=PERSON,
            )
        target_stimulus, = await SqlGraphStimuli(scenario.engine).read(UNIT)
        target = target_stimulus.graph_id
    elif kind == "other_stimulus_on_same_message":
        target_stimulus = replace(base, kind="dependency", eligible_at=AT + timedelta(seconds=1))
        target = guide
    else:
        text = "Generated fallback message"
        fields = {}
        if kind == "screened":
            text = "fixture-secret"
        if kind == "screened_after_join":
            media = blob(target)
            text = f"[image {media.sha256[:6]}]"
            fields["media_json"] = json.dumps([{
                "sha256": media.sha256, "media_type": media.media_type, "size": media.size,
            }])
            media_join = MediaJoin(
                store=FakeMediaObjectStore([MediaObject(
                    sha256=media.sha256, media_type=media.media_type, size=media.size,
                    source="inbound", title="fixture-secret", description="", content="",
                    created_at_ms=1,
                )]),
                screen=lambda _: None, metrics=Metrics(),
            )
        await _stored_message(scenario, target, text, **fields)

    model = WakeModel([])
    batch = WakeClaim(GROUP, (base, target_stimulus), NOW, "settled")
    assert await runner(scenario, model, media_join=media_join).run(batch) == WakeClosed()
    agenda = _block(model.prompt(), "changes").partition(">")[2]
    items = re.findall(r'<item kind="([^"]+)" time="([^"]+)"[^>]*>(.*?)</item>', agenda, re.S)
    label = (
        "supporting_record_changed" if kind == "other_stimulus_on_same_message" else "new_record"
    )
    assert [(kind, time) for kind, time, _ in items] == [
        (label, evidence_time(target_stimulus.eligible_at, NOW.astimezone(HONG_KONG))),
    ]
    handle = re.search(r"\[([^\]]+)\]", items[-1][2])
    assert handle is not None and target.rsplit(":", 1)[-1].startswith(handle[1])
    assert "The transcript has 1 new message" in agenda
    transcript = _block(model.prompt(), "transcript")
    assert f'cite="{guide}"' in transcript
    if target != guide:
        assert f'cite="{handle[1]}"' not in transcript
    if kind.startswith("screened"):
        assert 'withheld="1"' in transcript
        assert "fixture-secret" not in transcript


async def test_the_wake_transcript_opens_before_the_first_change(scenario):
    days = AT - timedelta(days=400)
    await _stored_message(scenario, "farther", "Omitted by the row limit.", at=days)
    await _stored_message(scenario, "old-first", "Earlier visible message one.",
                          at=days + timedelta(days=1))
    await _stored_message(scenario, "old-screened", "fixture-secret",
                          at=days + timedelta(days=2))
    await _stored_message(scenario, "old-deleted", "Withdrawn earlier message.",
                          at=days + timedelta(days=3))
    await _stored_message(scenario, "old-last", "Earlier visible message two.",
                          at=days + timedelta(days=4))
    await _stored_message(scenario, "old-other-room", "Other room's old message.",
                          at=AT - timedelta(minutes=1), room=OTHER_ROOM, person=OTHER)
    await _stored_message(scenario, "new-message", "New message at the cutoff.")
    async with scenario.engine.begin() as conn:
        message_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "old-deleted",
        ))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=message_id, sender_id="generated-sender", ts=int(AT.timestamp() * 1000),
        ))
    model = WakeModel([])
    assert await runner(scenario, model, prompt_window=4).run(
        claim(observation("new-message")),
    ) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert re.findall(r"<m [^>]*>([^<]+)</m>", transcript) == [
        "Earlier visible message one.", "Earlier visible message two.",
        "New message at the cutoff.",
    ]
    assert 'withheld="2"' in transcript


async def test_claimed_items_and_touched_intentions_and_situations_are_in_the_wake_agenda(scenario):
    await pointers(scenario)
    await scenario.item("claimed-row", body="Generated wake input")
    await intention(scenario, "touched-open")
    await write_edge(scenario, "touched-open", "claimed-row", "cites")
    shown = set()

    def observe():
        shown.update(pass_shown() or ())

    model = WakeModel([], observe)
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()
    agenda = model.prompt().split("<changes", 1)[1].split("</changes>", 1)[0]
    assert "claimed-row" in agenda and "touched-open" in agenda
    assert {"claimed-row", "touched-open"} <= shown


async def test_an_unreadable_claim_closes_alone_with_its_reason_in_a_live_wake(scenario):
    await stimulus(scenario, "visible")
    await scenario.item("operator-only", exposure="operator")
    hidden = replace(observation("operator-only"), room=ORIGIN)
    await SqlGraphStimuli(scenario.engine).append(hidden)
    now = AT + timedelta(seconds=2)
    model = WakeModel([])
    metrics = Metrics()
    poller = WakePoller(
        claim_store(scenario), runner(scenario, model),
        metrics, lambda: now,
        config=CognitionConfig(quiet_seconds=1, cooldown_seconds=0, batch_min=1),
    )

    for _ in range(2):
        await tick(poller)
        rows = await claim_rows(scenario)
        assert {(row["graph_id"], row["state"], row["close_reason"]) for row in rows} == {
            ("visible", "closed", None), ("operator-only", "closed", "outside_reading_scope"),
        }

    assert len(model.seen) == 1 and "operator-only" not in str(model.seen)
    assert not metrics.get("nora_wake_stimulus_parked_total")


async def _two_room_inputs(scenario):
    earlier = AT - timedelta(minutes=2)
    await _stored_message(scenario, "first-before", "Earlier first room.", at=earlier)
    await _stored_message(scenario, "second-before", "Earlier second room.",
                          at=earlier, room=OTHER_ROOM, person=OTHER)
    await _stored_message(scenario, "first-new", "New first room.")
    await _stored_message(scenario, "second-new", "New second room.", room=OTHER_ROOM, person=OTHER)
    await scenario.social("shared-post", PERSON)
    return (
        observation("first-new"),
        replace(observation("second-new"), room=OTHER_ROOM, identity=OTHER),
        GraphStimulus(UNIT, "new_item", "shared-post", AT, "social_item"),
    )


def _prompt_blocks(model):
    return ET.fromstring(f"<prompt>{model.prompt()}</prompt>")  # noqa: S314


async def test_a_unit_wake_shows_each_room_once(scenario):
    stimuli = await _two_room_inputs(scenario)
    scenario.persons = replace(scenario.persons, index={
        **scenario.persons.index, ("signal", PERSON): PERSON, ("signal", OTHER): OTHER,
    })
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(*stimuli)) == WakeClosed()
    prompt = _prompt_blocks(model)
    transcript = prompt.findall("transcript/rm/m")
    assert [line.text for line in transcript] == [
        "Earlier second room.", "New second room.", "Earlier first room.", "New first room.",
    ]
    assert [line.get("cite") for line in transcript if line.get("cite")] == [
        "second-new", "first-new",
    ]
    [post] = prompt.findall("changes/item")
    assert post.get("scope") == "unit"
    assert "shared-post" in "".join(prompt.find("changes").itertext())
    rooms = {room.get("id") for room in prompt.findall("what_you_can_read/rm")}
    assert len(rooms) == 2
    for block in ("members", "documents"):
        assert {room.get("id") for room in prompt.findall(f"{block}/rm")} == rooms
    assert {room.get("id") for room in prompt.findall("rooms/rm")} == rooms
    assert prompt.find("rooms").get("language") == "yue-Hant-HK"
    assert "language = " in prompt.find("rooms").get("legend")
    assert "reviewing the whole unit" in (prompt.findtext("presence") or "")
    assert [room.get("id") for room in prompt.findall("transcript/rm")] == sorted(rooms)
    assert all("room" not in line.attrib and "room_id" not in line.attrib for line in transcript)
    assert {person.get("id") for person in prompt.findall("members/p")} == {PERSON, OTHER}


class _Health:
    def __init__(self) -> None:
        self.calls = 0

    async def health(self) -> AdapterHealth:
        self.calls += 1
        return AdapterHealth(platform="signal", connected=True)


async def test_a_unit_wake_reads_each_room_and_each_platform_once(scenario):
    stimuli = await _two_room_inputs(scenario)
    scenario.persons = replace(scenario.persons, index={
        **scenario.persons.index, ("signal", PERSON): PERSON, ("signal", OTHER): OTHER,
    })
    third = Conversation("signal", frozenset({"third-room"}), frozenset({PERSON}),
                         primary_id="third-room", unit=UNIT)
    scenario.policy = Policy((*scenario.policy.rooms(), third))
    roster = FakeRosterSource(groups={ROOM: (frozenset({PERSON}),),
                                      OTHER_ROOM: (frozenset({OTHER}),),
                                      "third-room": (frozenset({PERSON}),)})
    health = _Health()
    model = WakeModel([])
    assert await runner(scenario, model, roster=roster, adapters={"signal": health}).run(
        claim(*stimuli)) == WakeClosed()
    assert Counter(roster.calls) == {ROOM: 1, OTHER_ROOM: 1, "third-room": 1}
    assert health.calls == 1
    prompt = _prompt_blocks(model)
    assert len(prompt.findall("rooms/rm")) == 3
    quiet = "rm[@id='room:f8f6f0613a07']"
    assert prompt.find(f"members/{quiet}") is not None
    assert prompt.find(f"transcript/{quiet}") is None
    assert prompt.find(f"documents/{quiet}") is None
    assert len(prompt.findall(f"members/p[@id='{PERSON}']")) == 1


async def test_a_post_claimed_twice_is_shown_once(scenario):
    await scenario.social("generated-story", PERSON)
    recorded = GraphStimulus(
        UNIT, "new_item", "generated-story", AT, "social_item", identity=PERSON,
    )
    read = replace(recorded, eligible_at=AT + timedelta(minutes=10), occurrence="media_reading")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(recorded, read)) == WakeClosed()
    posts = _prompt_blocks(model).findall("changes/item")
    assert len(posts) == 1
    assert "generated-story" in (posts[0].text or "")


async def test_an_unreadable_room_does_not_hide_the_others(scenario):
    stimuli = await _two_room_inputs(scenario)

    class UnreadableRoom(SqlTranscriptHistory):
        async def context_rows(self, q, **options):
            if ("signal", OTHER_ROOM) in q.rooms:
                raise OSError("fixture transcript unavailable")
            return await super().context_rows(q, **options)

    model = WakeModel([])
    transcripts = UnreadableRoom(scenario.engine)
    wake = runner(scenario, model, transcripts=transcripts)
    assert await wake.run(claim(*stimuli)) == WakeClosed()
    prompt = _prompt_blocks(model)
    lines = prompt.findall("transcript/rm/m")
    cited = [line.get("cite") for line in lines if line.get("cite")]
    assert cited == ["first-new"]
    groups = prompt.findall("transcript/rm")
    assert [room.get("status") for room in groups] == [None, "unavailable"]
    agenda = [item for item in prompt.findall("changes/item") if "second-new" in (item.text or "")]
    assert [item.get("room_id") for item in agenda] == [room_handle(f"signal:{OTHER_ROOM}")]


async def test_a_unit_wake_shows_every_rooms_intentions_and_situations(scenario):
    for key, origin in (("first-intention", ORIGIN), ("second-intention", f"signal:{OTHER_ROOM}"),
                        ("direct-intention", f"signal:{DM}")):
        await intention(scenario, key, origin_room=origin)
    await scenario.social("idle-post", PERSON)
    model = WakeModel([])
    stimulus = GraphStimulus(UNIT, "new_item", "idle-post", AT, "social_item")
    assert await runner(scenario, model).run(claim(stimulus)) == WakeClosed()
    standing = _block(model.prompt(), "intentions_and_situations")
    assert "first-intention" in standing and "second-intention" in standing
    assert f"Room {room_handle(ORIGIN)}" in standing
    assert f"Room {room_handle('signal:' + OTHER_ROOM)}" in standing
    assert "direct-intention" not in standing


async def test_the_same_waiting_changes_give_the_same_input(scenario):

    from nora.domain.ports import Roster
    from nora.infra.sql.room_roster import SqlRoomRosterStore
    from tests.infra.test_wake_claims import POLICY

    # Earlier conversation belongs in the transcript but never enters this replay slice.
    waiting = await _two_room_inputs(scenario)
    roster_store = SqlRoomRosterStore(scenario.engine)
    for room, person in ((ROOM, PERSON), (OTHER_ROOM, OTHER)):
        await roster_store.record(
            platform="signal", conversation_id=room,
            roster=Roster(available=True, members=(frozenset({person}),)),
            observed_at=AT - timedelta(minutes=1),
        )
    scenario.persons = replace(scenario.persons, index={
        **scenario.persons.index, ("signal", PERSON): PERSON, ("signal", OTHER): OTHER,
    })
    store = claim_store(scenario)
    prompts = []
    key_orders = []
    for start in waiting:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.delete(GRAPH_STIMULUS_CLAIM))
            await conn.execute(sa.delete(GRAPH_STIMULUS))
        for change in (s for s in waiting if s != start):
            await SqlGraphStimuli(scenario.engine).append(change)
        policy = replace(POLICY, batch_max=3)
        assert await store.claim(GROUP, AT, policy) is None
        await SqlGraphStimuli(scenario.engine).append(start)
        admitted = await store.claim(GROUP, AT, policy)
        assert admitted is not None
        key_orders.append(tuple(s.graph_id for s in admitted.stimuli))
        model = WakeModel([])
        assert await runner(scenario, model).run(admitted) == WakeClosed()
        prompts.append(model.prompt())
    assert key_orders == [("first-new", "second-new", "shared-post")] * 3
    assert prompts[0] == prompts[1] == prompts[2]


async def test_the_unit_tools_search_other_rooms_and_never_a_private_chat(scenario):
    await _stored_message(scenario, "local-observation", "Observed this room.")
    await _stored_message(scenario, "other-observation", "Cedar fixture meeting.",
                          room=OTHER_ROOM, person=OTHER)
    await _stored_message(scenario, "direct-observation", "Private fixture conversation.",
                          room=DM, person=OTHER, dm=True)
    await scenario.inferred_claim("direct-conclusion", "direct-observation")
    model = WakeModel([ScriptedTurn(tool_calls=[
        ("graph_search", {"sender": scenario.persons.by_person[OTHER].name,
                          "text": "Cedar fixture meeting"}),
        ("graph_read", {"id": "direct-conclusion"}),
        ("graph_read", {"id": "direct-observation"}),
    ])])
    outcome = await runner(scenario, model).run(claim(observation("local-observation")))
    assert outcome == WakeClosed()
    transcript = json.dumps(model.seen[-1])
    assert "Cedar fixture meeting" in transcript
    assert OTHER in transcript
    assert '"text": "direct-conclusion"' not in transcript
    assert "Private fixture conversation." not in transcript


async def test_a_wake_shows_what_was_just_settled(scenario):
    sentence = "Return the copper lantern to its owner."
    await intention(scenario, "recent-settlement", origin_room=ORIGIN, content=sentence,
                    state="ended", ending="achieved", ended_at=AT)
    await scenario.claim(
        "settlement-basis", content="The owner loaned the lantern.", state="retired",
    )
    await write_edge(scenario, "recent-settlement", "settlement-basis", "rests_on")
    await _stored_message(scenario, "settlement-witness", "A generated response.")
    await write_edge(scenario, "recent-settlement", "settlement-witness", "closed_by")
    model = WakeModel([])
    outcome = await runner(scenario, model).run(claim(observation("settlement-witness")))
    assert outcome == WakeClosed()
    standing = _block(model.prompt(), "intentions_and_situations")
    assert "Recently settled" in standing
    assert "recent-settlement" in standing and "settlement-witness" in standing
    assert "achieved" in standing
    assert f"Room {room_handle(ORIGIN)}" in standing
    assert sentence in standing and "The owner loaned the lantern." in standing
    assert not await SqlGraphStimuli(scenario.engine).read(UNIT)


@pytest.mark.parametrize("case", ["deadline", "withheld", "with-witness"])
async def test_a_verdict_names_the_intention_it_settled(scenario, case):
    id_ = "intention:" + "e7" * 16
    deadline = AT + timedelta(minutes=1)
    sentence = "Return the copper lantern after the exhibition."
    witness = "item:" + "b4" * 32
    await _stored_message(scenario, "next-write-source", "The room is ready.")
    if case == "with-witness":
        await intention(scenario, id_, origin_room=ORIGIN, content=sentence, state="ended",
                        ending="achieved", ended_at=deadline)
        await _stored_message(scenario, witness, "The lantern is back.", at=deadline)
        await write_edge(scenario, id_, witness, "closed_by")
    else:
        await intention(scenario, id_, origin_room=ORIGIN, content=sentence, deadline=deadline)
    await wire.intention_verifier(
        scenario.engine, lambda: deadline, max_poll_gap_seconds=900,
        room_slots=WakeRoomSlots(scenario.policy, slots(scenario)),
    ).run_once()
    verdict, = (s for s in await SqlGraphStimuli(scenario.engine).read(UNIT) if s.kind == "verdict")
    async with scenario.engine.begin() as conn:
        # Keep the verdict as recorded. The references must carry their current scope
        # even when their rows changed after verification.
        if case == "withheld":
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == id_).values(
                exposure="operator",
            ))
    model = WakeModel([])
    assert await runner(scenario, model).run(
        WakeClaim(GROUP, (verdict, observation("next-write-source")), await scenario.now(),
                  "settled"),
    ) == WakeClosed()
    evidence = _block(model.prompt(), "outcomes_and_corrections")
    assert "[reference]" not in evidence
    if case == "withheld":
        assert "Intention withheld" in evidence
        assert sentence not in evidence and id_ not in evidence
    else:
        assert re.search(r"Intention \[e[0-9a-f]*\] \(", evidence)
        assert sentence in evidence
    if case == "with-witness":
        assert re.search(r"Closing evidence \[b[0-9a-f]*\]", evidence)
    else:
        assert "No record closed this intention" in evidence


async def test_a_first_claim_links_to_the_person_it_is_about(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "first-about-source", "I prefer the copper lantern.")
    def proposal(subject):
        return {
            "op": "create_claim", "part": "trait",
            "content": "The speaker prefers copper lanterns.",
            "reasoning": "deduced", "confidence": "high", "citations": ["first-about-source"],
            "about": [{"target": subject, "reasoning": "deduced", "confidence": "high"}],
        }

    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {
        "operations": [proposal("person-here"), proposal("person-other")],
    })])])
    outcome = await runner(scenario, model).run(claim(observation("first-about-source")))
    assert outcome == WakeClosed()
    assert 'subject_id="person-here"' in model.prompt()
    assert 'subject_id="person-other"' not in model.prompt()
    assert "illegal_endpoints" in json.dumps(model.seen[-1])
    async with scenario.engine.connect() as conn:
        subjects = (await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "about",
        ))).all()
    assert subjects == ["person-here"]


async def test_a_unit_wake_shows_where_each_conversation_stands(scenario):
    await pointers(scenario)
    direct = f"signal:{DM}"
    await scenario.entity("room-direct", pointer_kind="room", pointer_ref=DM, origin_room=DM)
    await _stored_message(scenario, "woke", "The lantern plan moved.")
    for key, room, age in (("here", "room-here", 1), ("quiet", "room-other", 2),
                           ("sealed", "room-direct", 1), ("told", "room-here", 1)):
        await scenario.claim(f"stands-{key}", part="situation",
                             origin_room=direct if key == "told" else None,
                             content={"text": f"Fixture position {key}"},
                             asserted_at=AT - timedelta(days=age))
        await write_edge(scenario, f"stands-{key}", room, "about")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("woke"))) == WakeClosed()
    standing = _block(model.prompt(), "intentions_and_situations")
    lines = {key: next((line for line in standing.splitlines()
                        if f"Fixture position {key}" in line), None)
             for key in ("here", "quiet", "sealed")}
    assert lines["here"] is not None and lines["quiet"] is not None
    assert f"About room {room_handle('signal:' + ROOM)}" in lines["here"]
    assert f"About room {room_handle('signal:' + OTHER_ROOM)}" in lines["quiet"]
    here_at = evidence_time(AT - timedelta(days=1), NOW.astimezone(HONG_KONG))
    assert here_at in lines["here"] and "newer records" in lines["here"]
    assert "Fixture position sealed" not in model.prompt()
    assert "Fixture position told" not in standing


async def test_newer_facts_do_not_push_out_where_a_quiet_room_stands(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "woke", "The lantern plan moved.")
    await scenario.claim("stands-quiet", part="situation", asserted_at=AT - timedelta(days=60))
    await write_edge(scenario, "stands-quiet", "room-other", "about")
    for n in range(81):
        await scenario.claim(f"newer-{n}")
        await write_edge(scenario, f"newer-{n}", "room-here", "about")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("woke"))) == WakeClosed()
    assert "stands-quiet" in _block(model.prompt(), "intentions_and_situations")


async def test_a_first_note_links_to_the_conversation_it_is_about(scenario):
    await pointers(scenario)
    here, other = (room_handle(f"signal:{key}") for key in (ROOM, OTHER_ROOM))
    await _stored_message(scenario, "plan", "Let us plan the lantern walk.")
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [{
        "op": "create_claim", "part": "situation",
        "content": "They are planning a lantern walk.",
        "reasoning": "deduced", "confidence": "high", "citations": ["plan"],
        "about": [{"target": subject, "reasoning": "deduced", "confidence": "high"}],
    } for subject in (here, other, "room-unknown")]})])])
    assert await runner(scenario, model).run(claim(observation("plan"))) == WakeClosed()
    # `<rooms>` lists both by these IDs, and the profile of the one with a change has the same.
    assert f'subject_id="{here}"' in model.prompt()
    assert all(f'<rm id="{key}"' in model.prompt() for key in (here, other))
    async with scenario.engine.connect() as conn:
        subjects = (await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "about",
        ))).all()
    assert sorted(subjects) == ["room-here", "room-other"]
