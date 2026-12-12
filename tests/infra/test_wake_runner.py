"""Run the wake with a scripted model, scoped Postgres rows and its real tools."""

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterable, Callable
from dataclasses import replace
from datetime import timedelta
from itertools import permutations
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
from nora.app.wake_debrief import WakeDebriefRetry
from nora.app.wake_floor import WakeRoomFloor
from nora.app.wake_pass import WakePassRunner
from nora.app.wake_poller import WakePoller
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry
from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.domain.models import EditTarget, NormalizedMessage, PersonRef, Touch
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    MEDIA_ITEM,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.presence_events import cite_colocation_events, cite_episode_events
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    SOCIAL_ITEM,
)
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import WakeClaim, WakeClosed, WakeGroup, wire
from nora.memory.app.act_scope import pass_shown
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.obs.metrics import Metrics
from nora.testing import FakeMediaObjectStore
from nora.testing.fakes import FakeRosterSource
from nora.testing.scripted_agent import ScriptedTurn
from tests.fakes import dreamer_runtime_for
from tests.fixtures.dreamer_calls import _ScriptedModel
from tests.infra.test_graph_debrief import opening, wiring
from tests.infra.test_graph_propose import claim_payload
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers, reader
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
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
    scenario, model, *, turns=4, offered=wire.WAKE_TOOLS, admission=None, occasion="wake",
    rooms=None, prompt_window=20, media_join=None, roster=None, tagger=None, transcripts=None,
):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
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


async def test_a_post_claimed_twice_is_shown_once(scenario):
    await scenario.social("generated-story", PERSON)
    recorded = GraphStimulus(
        UNIT, "new_item", "generated-story", AT, "social_item", identity=PERSON,
    )
    read = replace(recorded, eligible_at=AT + timedelta(minutes=10), occurrence="media_reading")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(recorded, read)) == WakeClosed()
    posts = _prompt_blocks(model).findall("agenda/item")
    assert len(posts) == 1
    assert "generated-story" in (posts[0].text or "")


def _presence_lineage(people):
    return Lineage.of({ROW: tuple(LineageEntry(PRESENCE, person) for person in people)}).to_json()


async def _gathering_build(scenario, *, status="current"):
    async with scenario.engine.begin() as conn:
        return await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status=status,
        ).returning(ROLLUP_BUILD.c.id))


async def _gathering_spans(scenario, build, key, people, start, end=None, *, home=False, unit=UNIT):
    start_ms = int(start.timestamp() * 1000)
    end_ms = int((end or start).timestamp() * 1000)
    stays = tuple(f"{key}-stay-{i}" for i in range(len(people)))
    lineage = _presence_lineage(people)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": id_, "unit": unit, "kind": "aggregate", "table_name": table.name}
            for table, ids in ((PRESENCE_STAYS, stays), (ROLLUP_COLOCATION, (key,))) for id_ in ids
        ])
        await conn.execute(sa.insert(PRESENCE_STAYS), [
            {"graph_id": id_, "subject_id": person, "person_id": person, "identities": [person],
             "unit": unit, "circle_id": "fixture-circle", "started_ts": start_ms,
             "ended_ts": end_ms,
             "lat": 1.0, "lng": 2.0, "radius_m": 5.0, "fix_count": 3, "build_id": build,
             "build_lineage": _presence_lineage((person,)), "occurred_at": start,
             "asserted_at": start, "valid_from": start, "valid_to": end}
            for id_, person in zip(stays, people, strict=True)
        ])
        await conn.execute(sa.insert(ROLLUP_COLOCATION).values(
            graph_id=key, unit=unit, persons=list(people), build_id=build, build_lineage=lineage,
            lat=1.0, lng=2.0, radius_m=5.0, stay_count=len(people), place_label=key,
            at_home_of=[people[0]] if home else [], open=int(end is None), occurred_at=start,
            asserted_at=start, valid_from=start, valid_to=end or start, valid_from_ms=start_ms,
            valid_to_ms=end_ms, as_of_ms=end_ms,
        ))
    return stays


async def _gathering_post(scenario, key, at=AT):
    await scenario.social(key, PERSON)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(SOCIAL_ITEM).where(SOCIAL_ITEM.c.graph_id == key).values(
            source_kind="story_frame", caption="Generated gathering story",
            taken_at=at, seen_at=at, occurred_at=at, asserted_at=at,
            expires_at=at + timedelta(hours=24),
        ))
    return GraphStimulus(UNIT, "new_item", key, at, "social_item", identity=PERSON)


async def test_a_post_brings_the_gathering_it_belongs_to(scenario):
    await pointers(scenario)
    await scenario.social("generated-peer-post", OTHER)
    await write_edge(scenario, "generated-peer-post", "person-other", "about")
    build = await _gathering_build(scenario)
    people = (PERSON, OTHER)
    home = AT - timedelta(minutes=20)
    dinner = AT - timedelta(hours=4)
    earlier = AT - timedelta(days=4)
    for key, start, end in (
        ("home", home, None), ("dinner", dinner, dinner + timedelta(hours=1)),
        ("earlier", earlier, earlier + timedelta(hours=1)),
        ("fourth", AT - timedelta(days=7), AT - timedelta(days=7) + timedelta(hours=1)),
        ("future", AT + timedelta(minutes=5), None),
    ):
        await _gathering_spans(scenario, build, key, people, start, end, home=key == "home")
    post = await _gathering_post(scenario, "generated-dinner-post")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(post)) == WakeClosed()
    prompt = _prompt_blocks(model)
    related = prompt.findtext("related") or ""
    for key in ("home", "dinner", "earlier"):
        assert f"aggregate: {key} |" in related
        assert f"aggregate: {key}-stay-0 |" in related
    assert "open since" in related and "Fixture other reader" in related
    assert "generated-peer-post" in related
    assert "fourth" not in related and "future" not in related
    assert "person-other" not in {block.get("of") for block in prompt.findall("profile")}

    restricted = await reader(scenario).build(
        declaration("wake"), WakeInput((post,)), PassScope(READ, UNIT), NOW,
    )
    assert restricted.cause is None
    assert restricted.anchors.graph_ids == (post.graph_id, "person-here")

    async with scenario.engine.begin() as conn:
        message = await visual_message(conn, "fixture-gathering-photo", at=AT, stimulus=None)
        await write_media_items(conn, message, (blob("fixture-gathering-photo"),))
        photo = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id))
    assert photo is not None
    picture_wake = WakeModel([])
    picture = replace(observation(photo), source="media_item")
    assert await runner(scenario, picture_wake).run(claim(picture)) == WakeClosed()
    assert "aggregate: dinner |" in (_prompt_blocks(picture_wake).findtext("related") or "")

    # More than 80 exact seeds, with room to retain all posts and Standing.
    posts = [post]
    for i in range(13):
        at = AT - timedelta(days=10 + i)
        posts.append(await _gathering_post(scenario, f"generated-post-{i:02}", at))
        for j in range(3):
            start = at - timedelta(hours=j + 1)
            await _gathering_spans(scenario, build, f"bound-{i}-{j}", people, start, start)
    await intention(scenario, "generated-standing", origin_room=ORIGIN)
    crowded = WakeModel([])
    assert await runner(scenario, crowded).run(claim(*posts)) == WakeClosed()
    packed = _prompt_blocks(crowded)
    assert {item.text.split(" |", 1)[0].strip() for item in packed.findall("agenda/item")} == {
        f"item: {stimulus.graph_id}" for stimulus in posts
    }
    assert "generated-standing" in (packed.findtext("standing") or "")
    assert "rows" in packed.find("related").get("limit", "")


async def _gathering_changes(scenario, build, people, start, at, event):
    start_ms, at_ms = int(start.timestamp() * 1000), int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        for n, person in enumerate(people):
            key = f"generated-{event}-{n}"
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="item", table_name=PRESENCE_EVENT.name,
            ))
            await conn.execute(sa.insert(PRESENCE_EVENT).values(
                graph_id=key, unit=UNIT, subject_id=person, person_id=person, identities=[person],
                lineage=_presence_lineage((person,)), circle_id="fixture-circle", event=event,
                episode_ts=start_ms, at_ts=at_ms, source_healthy=True, proof_from_ts=at_ms,
                proof_to_ts=at_ms, occurred_at=at, asserted_at=at,
            ))
            await cite_episode_events(conn, PRESENCE_STAYS, build=build, subject=person,
                                      starts=(start_ms,))
        await cite_colocation_events(conn, build=build, unit=UNIT)
    return tuple(GraphStimulus(UNIT, "presence_change", f"generated-{event}-{n}", at,
                               PRESENCE_EVENT.name, identity=person)
                 for n, person in enumerate(people))


@pytest.mark.parametrize("order", tuple(permutations(("stay_began", "story", "stay_ended"))))
@pytest.mark.parametrize("write_claim", [False, True])
async def test_a_gathering_is_whole_in_any_order(scenario, order, write_claim):
    silent = "fixture-silent-member"
    scenario.persons = replace(scenario.persons, by_person={
        **scenario.persons.by_person, silent: PersonRef(silent, "Fixture silent reader"),
    })
    await pointers(scenario)
    await scenario.entity("person-silent", pointer_kind="identity", pointer_ref=silent)
    start, end = AT - timedelta(minutes=30), AT + timedelta(minutes=30)
    await _stored_message(scenario, "generated-plan", "Meet at the generated pier.",
                          at=start - timedelta(minutes=10))
    await write_edge(scenario, "generated-plan", "person-here", "about")
    people = (PERSON, OTHER, silent)
    build = await _gathering_build(scenario)
    gathering = "generated-pier-gathering"
    stays = await _gathering_spans(scenario, build, gathering, people, start, end)
    conclusion = "The fixture members gathered at the pier."
    for i, part in enumerate(order):
        if part == "story":
            changes = (await _gathering_post(scenario, "generated-story"),)
            await write_edge(scenario, "generated-story", "person-here", "about")
        else:
            changes = await _gathering_changes(scenario, build, people, start,
                                               start if part == "stay_began" else end, part)
        # Each departure wakes separately. The last member neither wrote nor posted.
        batches = [(change,) for change in changes] if part == "stay_ended" else [changes]
        for j, batch in enumerate(batches):
            first = i == 0 and j == 0
            turns = [ScriptedTurn(tool_calls=[("graph_propose", {"operations": [claim_payload(
                citations=[gathering], content=conclusion,
            )]})])] if first and write_claim else []
            model = WakeModel(turns)
            # Live admission timestamps the claim on the database clock.
            wake = WakeClaim(GROUP, tuple(batch), await scenario.now(), "settled")
            assert await runner(scenario, model).run(wake) == WakeClosed()
            prompt = model.prompt()
            if first and write_claim:
                async with scenario.engine.connect() as conn:
                    assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
                        EDGE.c.type == "cites", EDGE.c.dst_id == gathering,
                    )) == gathering
            if not first and write_claim:
                assert conclusion in prompt
        if i == len(order) - 1:
            assert "Meet at the generated pier." in prompt
            assert "Generated gathering story" in prompt
            assert all(f"aggregate: {key} |" in prompt for key in (*stays, gathering))
    async with scenario.engine.connect() as conn:
        citations = tuple(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id == gathering,
        )))
    assert citations == ((gathering,) if write_claim else ())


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
