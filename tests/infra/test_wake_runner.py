"""Run the wake with a scripted model, scoped Postgres rows and its real tools."""

import json
import re
import xml.etree.ElementTree as ET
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
from nora.app.cognition_agent_runner import DreamerAgentRunner
from nora.app.wake_debrief import WakeDebriefRetry
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_pass import WakePassRunner
from nora.app.wake_poller import WakePoller
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.domain.models import EditTarget, NormalizedMessage, Touch
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    INTENTION_VERDICT,
    LESSON_TALLY,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ActRefused, WakeClaim, WakeClosed, WakeFailed, WakeGroup, declare_act, wire
from nora.memory.app.act_scope import active_act_authority, pass_shown
from nora.obs.metrics import Metrics
from nora.testing import FakeMediaObjectStore
from nora.testing.fakes import FakeRosterSource
from nora.testing.scripted_agent import ScriptedTurn
from tests.fakes import dreamer_runtime_for
from tests.fixtures.dreamer_calls import _ScriptedModel
from tests.infra.test_graph_debrief import opening, wiring
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers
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
from tests.infra.test_room_busy import KEY, SUBJECT, service, slots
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
    scenario, model, *, turns=4, offered=wire.WAKE_TOOLS, admission=None, occasion="wake",
    rooms=None, prompt_window=20, media_join=None, roster=None, tagger=None, transcripts=None,
):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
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
        PresenceReader(policy=scenario.policy, adapters={}, rosters={"signal": roster}), None,
        lambda text: "fixture-secret" if "fixture-secret" in text else None,
        display_name="Nora", record_chars=4000, prompt_window=prompt_window, media_join=media_join,
    )
    instructions = DreamerInstructions(Path("nora/dreamer"), metrics=metrics)
    surface = wire.WakeToolSurface(
        admission or service(scenario, slots(scenario)),
        wire.graph_read_tools(scenario.engine, access, lineage, None, None),
        room_for, metrics, content_checks=False, offered=offered,
        allowed_operations=wire.WAKE_OPERATIONS,
    )
    runtime = dreamer_runtime_for(
        models=model, metrics=metrics,
        retry=RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0),
    )
    return WakePassRunner(
        rooms=rooms if rooms is not None else floor,
        assembler=wire.pass_assembler(scenario.engine, access, lineage, None, None),
        surface=surface, agent=DreamerAgentRunner(
            runtime=runtime, metrics=metrics, bound_tool_arguments=True,
        ),
        instructions=instructions, budget=AdaptorBudget(turns, 5000, 1000, 30.0),
        model="scripted", revisions=revisions.current, occasion=occasion,
    )


def claim(*stimuli: GraphStimulus) -> WakeClaim:
    return WakeClaim(GROUP, stimuli, NOW, "settled")


def observation(id_: str) -> GraphStimulus:
    return GraphStimulus(UNIT, "new_item", id_, AT, "messages", ROOM, PERSON)


def _block(prompt: str, name: str) -> str:
    return prompt.split(f"<{name} ", 1)[1].split(f"</{name}>", 1)[0]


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

    agenda = _block(model.prompt(), "agenda").partition(">")[2].strip()
    assert agenda == "The transcript has 2 new messages marked with `item` as the graph ID to cite."
    transcript = _block(model.prompt(), "transcript")
    assert transcript.count(' item="') == 2
    assert dict(re.findall(r'<m [^>]*item="([^"]+)"[^>]*>([^<]+)</m>', transcript)) == {
        "12a": "I reserved Cedar Hall.", "b": "The doors open at six.",
    }
    for text in ("We still need a venue.", "Thanks for booking.", "I will bring the projector."):
        assert any(text in line and ' item="' not in line for line in transcript.splitlines()[1:])
    assert 'source_id="' not in transcript
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id == first_id,
        )) == first_id


@pytest.mark.parametrize("kind", [
    "attachment", "reaction", "edit", "direct", "screened", "screened_after_join",
    "other_stimulus_on_same_message",
])
async def test_a_claim_the_transcript_cannot_show_stays_in_the_agenda(scenario, kind):
    guide = "fixture-visible"
    read_room = DM if kind == "direct" else ROOM
    await _stored_message(
        scenario, guide, "Generated visible message", room=read_room,
        dm=kind == "direct", person=OTHER if kind == "direct" else PERSON,
    )
    base = replace(observation(guide), room=read_room,
                   identity=OTHER if kind == "direct" else PERSON)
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
        room = read_room
        person = OTHER if room != ROOM else PERSON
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
        await _stored_message(scenario, target, text, room=room, person=person,
                              dm=kind == "direct", **fields)
        target_stimulus = replace(target_stimulus, room=room, identity=person)

    model = WakeModel([])
    reading_room = f"signal:{read_room}"
    group = WakeGroup(UNIT, reading_room) if kind == "direct" else GROUP
    batch = WakeClaim(group, (base, target_stimulus), NOW, "settled")
    assert await runner(scenario, model, media_join=media_join).run(batch) == WakeClosed()
    agenda = _block(model.prompt(), "agenda").partition(">")[2]
    items = re.findall(r'<item kind="([^"]+)" time="([^"]+)"[^>]*>(.*?)</item>', agenda, re.S)
    assert [(kind, time) for kind, time, _ in items] == [
        (s.kind, s.eligible_at.isoformat())
        for s in ((base, target_stimulus) if kind == "direct" else (target_stimulus,))
    ]
    handle = re.search(r"(?:item|event): ([^ |]+) \|", items[-1][2])
    assert handle is not None and target.rsplit(":", 1)[-1].startswith(handle[1])
    if kind == "direct":
        assert "The transcript has" not in agenda and "<m " not in model.prompt()
    else:
        assert "The transcript has 1 new message" in agenda
        transcript = _block(model.prompt(), "transcript")
        assert f'item="{guide}"' in transcript
        if target != guide:
            assert f'item="{handle[1]}"' not in transcript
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


async def test_claimed_items_and_touched_open_intentions_are_in_the_wake_agenda(scenario):
    await pointers(scenario)
    await scenario.item("claimed-row", body="Generated wake input")
    await intention(scenario, "touched-open")
    await write_edge(scenario, "touched-open", "claimed-row", "cites")
    shown = set()

    def observe():
        shown.update(pass_shown() or ())

    model = WakeModel([], observe)
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()
    agenda = model.prompt().split("<agenda", 1)[1].split("</agenda>", 1)[0]
    assert "claimed-row" in agenda and "touched-open" in agenda
    assert {"claimed-row", "touched-open"} <= shown


async def test_an_unreadable_claim_releases_then_parks_in_a_live_wake(scenario):
    await stimulus(scenario, "visible")
    await scenario.item("operator-only", exposure="operator")
    hidden = replace(observation("operator-only"), room=ORIGIN)
    await SqlGraphStimuli(scenario.engine).append(hidden)
    now = AT + timedelta(seconds=2)
    model = WakeModel([])
    room_slots = slots(scenario)
    debrief, _ = wiring(scenario)
    retry = WakeDebriefRetry(
        debrief, debrief.store, WakeRoomSlots(scenario.policy, room_slots), room_slots,
    )
    metrics = Metrics()
    poller = WakePoller(
        claim_store(scenario), runner(scenario, model), retry,
        metrics, lambda: now, config=CognitionConfig(quiet_seconds=1, cooldown_seconds=0),
    )

    for attempts in range(1, 4):
        await tick(poller)
        state = "released" if attempts < 3 else "parked"
        rows = await claim_rows(scenario)
        assert {(row["graph_id"], row["state"], row["attempts"]) for row in rows} == {
            (id_, state, attempts) for id_ in ("visible", "operator-only")
        }

    assert model.seen == []
    assert metrics.get("nora_wake_stimulus_parked_total") == 2


async def test_wake_reports_a_reached_turn_bound(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_read", {"id": "claimed-row"})])])
    assert await runner(scenario, model, turns=1).run(
        claim(observation("claimed-row")),
    ) == WakeFailed("bound")
    assert model.turn == 1


async def test_wake_offers_only_graph_tools_and_its_one_objective(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()
    assert model.tools == {"graph_propose", "graph_commit", "graph_search", "graph_read"}
    instruction = DreamerInstructions(Path("nora/dreamer"), metrics=Metrics()).for_objective("wake")
    assert model.system == instruction.text
    assert set(instruction.versions) == {"wake", "dreamer"}


async def test_wake_guidance_follows_the_offered_surface(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([])
    assert await runner(scenario, model, offered={"graph_read", "graph_commit"}).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    catalogue = model.prompt().split("<tool_catalogue", 1)[1].split("</tool_catalogue>", 1)[0]
    assert "graph_read" in catalogue and "graph_commit" in catalogue
    assert "graph_propose" not in catalogue and "graph_search" not in catalogue
    assert "your reply promises" not in catalogue


async def test_wake_act_pass_refuses_an_act(scenario):
    await scenario.item("claimed-row")

    def observe():
        authority = active_act_authority()
        assert authority is not None
        with pytest.raises(ActRefused, match="non_engagement_pass"):
            declare_act("platform.reply", ORIGIN, event="fixture", authority=authority)

    model = WakeModel([], observe)
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()


async def test_claimed_verdict_and_registered_correction_are_lesson_evidence(scenario):
    self_id = "fixture-wake-bot"
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    records = SqlRecordStore(
        scenario.engine, registration=registration,
        self_ids=lambda platform: frozenset({self_id}) if platform == "signal" else frozenset(),
    )
    for index, (sender, own, body) in enumerate((
        (PERSON, False, "Please use the original title next time."),
        (self_id, True, "Please use my own title next time."),
        (PERSON, False, "I prefer the third title."),
        (PERSON, False, "The generated title was ready."),
    )):
        sent_at = AT + timedelta(seconds=index)
        msg = NormalizedMessage(
            "signal", ROOM, "group", sender, None, int(sent_at.timestamp() * 1000), body, {},
            mentions=frozenset({self_id}) if index < 2 else frozenset(),
        )
        await records.append(message=msg, is_nora=own, person_id=None if own else PERSON)
    await scenario.item(
        "previous-room-unit", unit="other-unit", body="A different unit's transcript.",
        at=AT + timedelta(seconds=2),
    )
    deadline = AT + timedelta(minutes=1)
    await intention(scenario, "claimed-deadline", origin_room=ORIGIN, deadline=deadline)
    await intention(scenario, "unclaimed-deadline", origin_room=ORIGIN,
                    deadline=deadline + timedelta(seconds=1))
    room_slots = WakeRoomSlots(scenario.policy, slots(scenario))
    verifier = wire.intention_verifier(
        scenario.engine, lambda: deadline, max_poll_gap_seconds=900, room_slots=room_slots,
    )
    await verifier.run_once()
    stimuli = await SqlGraphStimuli(scenario.engine).read(UNIT)
    verdict, = (s for s in stimuli if s.kind == "verdict")
    await wire.intention_verifier(
        scenario.engine, lambda: deadline + timedelta(seconds=1), max_poll_gap_seconds=900,
        room_slots=room_slots,
    ).run_once()
    assert sum(s.kind == "verdict" for s in await SqlGraphStimuli(scenario.engine).read(UNIT)) == 2
    assert any(s.cues == ("self_reference",) for s in stimuli)
    assert {s.kind for s in stimuli} == {"strong_cue", "new_item", "verdict"}
    model = WakeModel([])
    latest = await scenario.now()
    assert await runner(scenario, model).run(
        WakeClaim(GROUP, stimuli, latest, "settled"),
    ) == WakeClosed()
    evidence = model.prompt().split("<lesson_evidence", 1)[1].split("</lesson_evidence>")[0]
    assert "Intention verdicts and possible corrections" in evidence
    handle = re.search(r"aggregate: ([0-9a-f]+) \|", evidence)
    assert handle and verdict.graph_id.rsplit(":", 1)[-1].startswith(handle[1])
    assert verdict.graph_id not in evidence and 'kind="verdict"' in evidence
    assert "intention=claimed-deadline" in evidence
    assert '"ending": "unknown"' in evidence
    assert f'"ended_at": "{deadline.isoformat()}"' in evidence
    assert f"owed_to={scenario.persons.by_person[PERSON].name}" in evidence
    assert "unclaimed-deadline" not in evidence
    assert "Please use the original title next time." in evidence
    assert "Please use my own title next time." not in evidence
    assert "I prefer the third title." not in evidence
    assert "The generated title was ready." not in evidence
    transcript = model.prompt().split("<transcript", 1)[1].split("</transcript>")[0]
    assert "The generated title was ready." in transcript
    assert "A different unit" not in transcript


async def test_wake_with_a_room_busy_write_fails_with_the_refusal(scenario):
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    payload = {"operations": [opening(op="revise", base=SUBJECT)]}
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_commit", payload)])])
    row = GraphStimulus(UNIT, "review_time", SUBJECT, AT, "clock", ORIGIN)
    assert await runner(scenario, model, admission=service(scenario, room_slots)).run(
        claim(row),
    ) == WakeFailed("room_busy")
    assert model.turn == 2
    assert "room_busy" in json.dumps(model.seen[-1])


async def _folded_exclusion(scenario, read, excluded):
    target = "fixture-fold-target"
    if read in ("grade", "edge"):
        await scenario.claim(target, part="guess", prediction="Fixture prediction", window_end=AT)
        await scenario.claim("fixture-grade", part="grade", grade="refuted",
                             excluded_identities=[excluded] if read == "grade" else [])
        await write_edge(scenario, "fixture-grade", target, "grades")
        if read == "edge":
            async with scenario.engine.begin() as conn:
                await conn.execute(sa.update(EDGE).where(EDGE.c.src_id == "fixture-grade")
                                   .values(excluded_identities=[excluded]))
        return target, "grade=refuted"
    tally = read != "support"
    await scenario.claim(target, part="lesson" if tally else "fact")
    table, fields = ((LESSON_TALLY, {"support": 2, "contradiction": 1}) if tally else
                     (CLAIM_SUPPORT, {"support_count": 2, "last_evidenced_at": AT}))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="fixture-fold", unit=UNIT, kind="aggregate", table_name=table.name,
        ))
        await conn.execute(sa.insert(table).values(
            graph_id="fixture-fold", unit=UNIT, claim_id=target, excluded_identities=[excluded],
            kind="aggregate", basis="computed", writer="fixture", state="live", asserted_at=AT,
            **fields,
        ))
    return target, "support=2, contradiction=1" if tally else "support=2, last evidenced="


@pytest.mark.parametrize("read", [
    "prefetch", "tool", "transcript", "none", "history", "grade", "edge", "tally", "support",
    "revise", "close",
])
async def test_a_unit_wake_never_writes_past_an_exclusion_it_read(scenario, read):
    from tests.infra.test_condition_matcher import _health
    from tests.infra.test_graph_debrief import AUTHORITY, WALL, send
    from tests.infra.test_graph_propose import claim_payload

    excluded = "fixture-excluded"
    await _stored_message(scenario, "source-message", "The fixture report arrived.")
    await scenario.claim("restricted-note", excluded_identities=[excluded],
                         content={"text": "Restricted fixture note"})
    if read == "prefetch":
        await write_edge(scenario, "restricted-note", "source-message", "cites")
    operation = opening(citations=["source-message"])
    calls = [("graph_read", {"id": "restricted-note"})] if read in ("tool", "history") else []
    folded = read in ("grade", "edge", "tally", "support", "revise", "close")
    if folded:
        target, rendered = await _folded_exclusion(scenario, read, excluded)
        calls.append(("graph_read", {"id": target, "depth": 0}))
    if read in ("revise", "close"):
        await intention(scenario, "fixture-base", origin_room=ORIGIN, asserted_at=WALL,
                        done_when={"own_delivery": True})
        calls.append(("graph_read", {"id": "fixture-base"}))
        operation = opening(op="revise", base="fixture-base", citations=["source-message"])
    if read == "close":
        _, acts = wiring(scenario, [])
        witness = await send(acts, replace(AUTHORITY, intention="fixture-base"))
        await _health(scenario.engine, "platform.reply", "up", unit=UNIT)
        calls.append(("graph_read", {"id": witness}))
        operation = {"op": "close", "base": "fixture-base", "witness": witness}
    operations = {"operations": [operation]}
    if read == "transcript":
        await _stored_message(
            scenario, "restricted-transcript", "An older restricted fixture message.",
            at=AT - timedelta(minutes=2), excluded_identities=[excluded],
        )
    if read == "history":
        calls.append(("graph_propose", {"operations": [claim_payload(
            citations=["source-message"], content="The generated report was received.",
        )]}))
    else:
        calls.append(("graph_commit", operations))

    class RemovingWakeModel(WakeModel):
        async def stream(self, *args, **kwargs):
            if (read == "prefetch" and self.turn == 0) or (
                read in ("tool", "history") and self.turn == 1
            ):
                async with scenario.engine.begin() as conn:
                    await conn.execute(sa.update(CLAIM).where(
                        CLAIM.c.id == "restricted-note",
                    ).values(state="hidden"))
            async for event in super().stream(*args, **kwargs):
                yield event

    model = RemovingWakeModel([ScriptedTurn(tool_calls=calls)])
    options = (
        {"occasion": "wake_history", "offered": wire.WAKE_HISTORY_TOOLS}
        if read == "history" else {}
    )
    wake = runner(scenario, model, turns=6, **options)
    outcome = await wake.run(claim(observation("source-message")))
    assert isinstance(outcome, WakeClosed)
    if read == "prefetch":
        assert "Restricted fixture note" in model.prompt()
    elif read in ("tool", "history"):
        assert "Restricted fixture note" in json.dumps(model.seen[-1])
    elif read == "transcript":
        assert "An older restricted fixture message." in model.prompt()
    elif folded:
        assert rendered in json.dumps(model.seen)
    statement = sa.select(INTENTION.c.excluded_identities).where(INTENTION.c.id != "fixture-base")
    if read == "close":
        statement = sa.select(INTENTION.c.excluded_identities).where(INTENTION.c.state == "ended")
    if read == "history":
        statement = sa.select(CLAIM.c.excluded_identities).where(CLAIM.c.occasion == "wake_history")
    async with scenario.engine.connect() as conn:
        [stored] = (await conn.scalars(statement)).all()
    assert stored == ([excluded] if read != "none" else [])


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
    transcript = prompt.findall("transcript/m")
    assert [line.text for line in transcript] == [
        "Earlier second room.", "New second room.", "Earlier first room.", "New first room.",
    ]
    assert [line.get("item") for line in transcript if line.get("item")] == [
        "second-new", "first-new",
    ]
    [post] = prompt.findall("agenda/item")
    assert post.get("room") == "unit"
    assert "shared-post" in "".join(prompt.find("agenda").itertext())
    for block in ("members", "presence", "documents"):
        assert {room.get("binding") for room in prompt.findall(f"{block}/room")} == {
            ORIGIN, f"signal:{OTHER_ROOM}",
        }
    assert {person.get("id") for person in prompt.findall("members/room/person")} == {PERSON, OTHER}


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
    assert [line.get("item") for line in prompt.findall("transcript/m") if line.get("item")] == [
        "first-new",
    ]
    assert prompt.find("transcript/room").get("status") == "unavailable"
    agenda = [item for item in prompt.findall("agenda/item") if "second-new" in (item.text or "")]
    assert [item.get("room") for item in agenda] == [f"signal:{OTHER_ROOM}"]


async def test_a_unit_wake_shows_every_rooms_open_intentions(scenario):
    for key, origin in (("first-intention", ORIGIN), ("second-intention", f"signal:{OTHER_ROOM}"),
                        ("direct-intention", f"signal:{DM}")):
        await intention(scenario, key, origin_room=origin)
    await scenario.social("idle-post", PERSON)
    model = WakeModel([])
    stimulus = GraphStimulus(UNIT, "new_item", "idle-post", AT, "social_item")
    assert await runner(scenario, model).run(claim(stimulus)) == WakeClosed()
    standing = _block(model.prompt(), "standing")
    assert "first-intention" in standing and "second-intention" in standing
    assert f"room={ORIGIN}" in standing and f"room=signal:{OTHER_ROOM}" in standing
    assert "direct-intention" not in standing


async def test_the_same_waiting_changes_give_the_same_input(scenario, monkeypatch, capsys):
    from contextlib import asynccontextmanager

    from nora.app import composition_wake_history
    from nora.app.graph_replay import _entry
    from nora.domain.ports import Roster
    from nora.infra.sql.graph_replay_prepare import bootstrap_ready
    from nora.infra.sql.room_roster import SqlRoomRosterStore
    from tests.infra.test_replay_receipt import ScriptedReplay, receipts
    from tests.infra.test_wake_claims import POLICY

    # Earlier conversation belongs in the transcript but never enters this replay slice.
    waiting = await _two_room_inputs(scenario)
    await bootstrap_ready(scenario.engine)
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

    replay = ScriptedReplay(scenario, [([], 4)] * len(waiting))

    @asynccontextmanager
    async def dependencies(cfg, *, inspect):
        yield receipts(scenario), replay, 3

    monkeypatch.setattr(composition_wake_history, "replay_dependencies", dependencies)
    assert await _entry([
        "--config", "config.example.toml", "--unit", UNIT, "--since", AT.isoformat(),
        "--until", AT.isoformat(),
    ]) == 0
    capsys.readouterr()
    assert len(replay.calls) == 1
    [historical] = replay.calls
    assert tuple(s.graph_id for s in historical.stimuli) == key_orders[0]
    live = ET.fromstring(f"<prompt>{prompts[0]}</prompt>")  # noqa: S314
    history = _prompt_blocks(replay.models[0])
    for block in (live, history):
        for name in ("presence", "tool_catalogue"):
            if block is history and name == "presence":
                assert all(
                    room.get("status") == "unavailable"
                    and room.get("cause")
                    == composition_wake_history.REPLAY_PRESENCE_UNAVAILABLE_CAUSE
                    for room in block.findall("presence/room")
                )
            block.remove(block.find(name))
    assert replay.models[0].tools == model.tools - {"graph_commit"}
    assert ET.tostring(live) == ET.tostring(history)


async def test_the_unit_tools_search_other_rooms_and_mark_direct_claims(scenario):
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
    assert scenario.persons.by_person[OTHER].name in transcript
    assert "origin=DM" in transcript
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
    standing = _block(model.prompt(), "standing")
    assert "Recently settled" in standing
    assert "recent-settlement" in standing and "settlement-witness" in standing
    assert "achieved" in standing and f"room={ORIGIN}" in standing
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
        if case == "with-witness":
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == id_).values(
                excluded_identities=["fixture-excluded-intention"],
            ))
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == witness).values(
                excluded_identities=["fixture-excluded-answer"],
            ))
            assert await conn.scalar(sa.select(INTENTION_VERDICT.c.excluded_identities)) == []
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_commit", {
        "operations": [opening(citations=["next-write-source"])],
    })])]) if case == "with-witness" else WakeModel([])
    assert await runner(scenario, model).run(
        WakeClaim(GROUP, (verdict, observation("next-write-source")), await scenario.now(),
                  "settled"),
    ) == WakeClosed()
    evidence = _block(model.prompt(), "lesson_evidence")
    assert "[reference]" not in evidence
    if case == "withheld":
        assert "intention=withheld" in evidence
        assert sentence not in evidence and id_ not in evidence
    else:
        assert re.search(r"intention=e[0-9a-f]* \(", evidence)
        assert sentence in evidence
    if case == "with-witness":
        assert re.search(r"witness=b[0-9a-f]*", evidence)
        async with scenario.engine.connect() as conn:
            stored = await conn.scalar(sa.select(INTENTION.c.excluded_identities).where(
                INTENTION.c.id != id_,
            ))
        assert set(stored) == {"fixture-excluded-intention", "fixture-excluded-answer"}
    else:
        assert "no witness closed it" in evidence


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
    assert 'of="person-here"' in model.prompt() and 'of="person-other"' not in model.prompt()
    assert "illegal_endpoints" in json.dumps(model.seen[-1])
    async with scenario.engine.connect() as conn:
        subjects = (await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "about",
        ))).all()
    assert subjects == ["person-here"]
