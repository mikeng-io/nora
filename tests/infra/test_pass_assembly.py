"""Assemble a pass using real scoped anchor and retrieval readers."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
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
from nora.agent.toolkit.rooms import ROOM_ACTIVITY_WINDOW_HOURS
from nora.agent.tools import build_tools
from nora.domain.blocks import ContextBlock
from nora.domain.events import Event
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.models import PersonRef
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.self_presence import PresenceReader
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_RESTORE_REVOCATION
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.memory import AnchorItem, CalledInput, ProactiveInput, ReviewInput, WakeInput, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.pass_assembly import PassAssembler
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.app.retrieval import RetrievalService
from nora.obs.metrics import Metrics
from nora.subject import sandbox_as_of
from nora.testing import FakeAdapter, FakeAgentRunner, FakeRecordStore
from nora.testing.context_blocks import compose_fixture
from nora.testing.query_embedder import FakeQueryEmbedder
from tests import limits
from tests.fakes import SinkSender
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers, reader
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    Scenario,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_situation_staleness import intention, refuse_count
from tests.unit.test_fire_path import _fire_path, _send_turns

scenario = scope_scenario


class CountedRetrieval(SqlRetrieval):
    def __init__(self, scenario: Scenario) -> None:
        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        lineage = LineagePolicy.from_policy(scenario.policy, access=access)
        super().__init__(scenario.engine, access, lineage, None)
        self.reads = []
        self.follows_links = []

    @asynccontextmanager
    async def open_retrieval(self, room, concerns, as_of, bounds, now, **how):
        self.reads.append((room, concerns, as_of, bounds, now))
        async with super().open_retrieval(room, concerns, as_of, bounds, now, **how) as graph:
            yield graph
            self.follows_links.append(graph._read.follows_links)


def _assembler(scenario: Scenario) -> PassAssembler:
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.pass_assembler(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        FakeQueryEmbedder(), None,
    )


def _counted(scenario: Scenario) -> tuple[PassAssembler, CountedRetrieval]:
    retrieval = CountedRetrieval(scenario)
    service = RetrievalService(retrieval, FakeQueryEmbedder())
    return PassAssembler(reader(scenario), service), retrieval


class ControlledClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.timeouts = 0

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def timeout(self, seconds: float):
        return ControlledTimeout(self, seconds)


class ControlledTimeout:
    def __init__(self, clock: ControlledClock, seconds: float) -> None:
        self._clock = clock
        self._seconds = seconds

    async def __aenter__(self):
        self._clock.timeouts += 1
        self._started = self._clock.time()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is None and self._clock.time() - self._started >= self._seconds:
            raise TimeoutError
        return False


class DelayedRetrieval(RetrievalService):
    def __init__(self, retrieval: SqlRetrieval, delay: float,
                 clock: ControlledClock | None = None) -> None:
        super().__init__(retrieval, FakeQueryEmbedder())
        self._delay = delay
        self._clock = clock

    async def read_claims(self, *args, **kwargs):
        result = await super().read_claims(*args, **kwargs)
        await self._delay_read()
        return result

    async def retrieve(self, *args, **kwargs):
        result = await super().retrieve(*args, **kwargs)
        await self._delay_read()
        return result

    async def _delay_read(self):
        if self._clock is not None:
            self._clock.advance(self._delay)
            return
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        completion = loop.time() + self._delay
        # Advance the real timeout scheduler while the read is still in flight.
        with patch.object(loop, "time", return_value=completion):
            loop.call_at(completion, ready.set)
            await ready.wait()


def _floor() -> tuple[ContextBlock, ...]:
    return (
        ContextBlock("members", compose_fixture("Fixture members"), order=300),
        ContextBlock("transcript", compose_fixture("Fixture transcript"), order=-300),
    )


def _elements(assembled):
    return ElementTree.fromstring("<context>" + assembled.render() + "</context>")  # noqa: S314


async def _called(scenario):
    await pointers(scenario)
    await scenario.item("called-item", body="Could you read this fixture?")
    return CalledInput(AnchorItem("called-item", "Could you read this fixture?", (PERSON, OTHER)))


async def test_the_question_is_embedded_while_the_anchors_are_read(scenario, monkeypatch) -> None:
    data = await _called(scenario)
    asked = asyncio.Event()

    class Embedder(FakeQueryEmbedder):
        async def embed_query(self, text):
            asked.set()
            return await super().embed_query(text)

    anchors, embedder = reader(scenario), Embedder()
    build = anchors.build

    async def build_once_asked(*args, **kwargs):
        async with asyncio.timeout(5):
            await asked.wait()
        return await build(*args, **kwargs)

    monkeypatch.setattr(anchors, "build", build_once_asked)
    service = RetrievalService(CountedRetrieval(scenario), embedder)
    result = await PassAssembler(anchors, service).assemble(
        "called", data, _floor(), SCOPE, NOW)
    assert result.status != "unavailable"
    assert embedder.calls == ["Could you read this fixture?"]


async def test_called_renders_steady_blocks_floor_people_standing_and_related_in_order(
    scenario,
) -> None:
    data = await _called(scenario)
    await intention(scenario, "local-intention")
    await write_edge(scenario, "local-intention", "called-item", "cites")
    floor = _floor()
    context = await _assembler(scenario).assemble("called", data, floor, SCOPE, NOW)
    elements = _elements(context)
    assert [(element.tag, element.get("subject_id")) for element in elements] == [
        ("members", None), ("lessons", None), ("profiles", None),
        ("intentions_and_situations", None), ("connected_records", None), ("transcript", None),
    ]
    assert [profile.get("subject_id") for profile in elements.find("profiles")] == [
        "nora-pointer", "room-here", "unit-pointer", "person-other", "person-here",
    ]
    assert "called-item" in elements.find("connected_records").text
    assert "local-intention" in elements.find("intentions_and_situations").text
    assert (context.blocks[0], context.blocks[-1]) == floor


async def test_called_retrieves_once_and_excludes_presented_claims_from_related(scenario) -> None:
    data = await _called(scenario)
    await scenario.claim("presented-claim")
    await write_edge(scenario, "presented-claim", "person-here", "about")
    await scenario.claim("related-claim")
    await write_edge(scenario, "related-claim", "called-item", "cites")
    assembler, adapter = _counted(scenario)
    context = await assembler.assemble("called", data, _floor(), SCOPE, NOW)
    assert len(adapter.reads) == 1
    (read,) = adapter.reads
    assert read[0] == SCOPE.room
    assert read[1] == frozenset({PERSON, OTHER})
    elements = _elements(context)
    assert "presented-claim" in "".join(elements.find("profiles").itertext())
    assert "related-claim" in elements.find("connected_records").text
    assert "claim: presented-claim" not in elements.find("connected_records").text


async def test_failed_anchors_mark_every_presentation_unavailable_and_keep_floor(scenario) -> None:
    data = await _called(scenario)
    floor = _floor()
    assembler, adapter = _counted(scenario)
    assert (await assembler.assemble("called", data, floor, SCOPE, NOW)).status == "ok"
    with refuse_count(scenario.engine, "(entity.pointer_kind, entity.pointer_ref) IN"):
        context = await assembler.assemble("called", data, floor, SCOPE, NOW)
    assert (context.status, context.cause) == (
        "unavailable", "anchor_read_failed",
    )
    assert len(adapter.reads) == 1
    assert tuple(block for block in context.blocks if block in floor) == floor
    blocks = [element for element in _elements(context) if element.tag not in {
        "members", "transcript",
    }]
    assert {element.tag for element in blocks} == {
        "profiles", "lessons", "intentions_and_situations", "connected_records",
    }
    assert {element.attrib["status"] for element in blocks} == {"unavailable"}
    assert {element.attrib["cause"] for element in blocks} == {"anchor_read_failed"}
    assert all(element.text is None for element in blocks)


async def test_review_skips_intentions_and_renders_only_the_floor_when_nothing_is_due(scenario):
    await intention(scenario, "due-for-review", deadline=NOW)
    floor = _floor()
    assembler, adapter = _counted(scenario)
    context = await assembler.assemble("review", ReviewInput(), floor, SCOPE, NOW)
    assert context.status == "nothing_found"
    assert len(adapter.reads) == 1
    assert context.blocks == floor
    assert [element.tag for element in _elements(context)] == ["members", "transcript"]


@pytest.mark.parametrize("kind", ["called", "proactive", "live", "wake", "review"])
async def test_only_an_answer_leaves_places_for_what_links_lead_to(scenario, kind):
    called = await _called(scenario)
    data = {"wake": WakeInput(()), "review": ReviewInput(guesses=("called-item",)),
            "proactive": ProactiveInput(None, called.item)}.get(kind, called)
    assembler, retrieval = _counted(scenario)

    await assembler.assemble(kind, data, (), SCOPE, NOW)

    assert set(retrieval.follows_links) == {kind == "called"}


async def test_as_of_passes_through_to_the_real_retrieval(scenario) -> None:
    data = await _called(scenario)
    cutoff = await scenario.now()
    await scenario.item("later-quote")
    data = replace(data, quotes="later-quote")
    assembler, adapter = _counted(scenario)
    context = await assembler.assemble(
        "called", data, _floor(), replace(SCOPE, as_of=cutoff), await scenario.now(),
    )
    (read,) = adapter.reads
    assert (read[2], read[3].until) == (cutoff, cutoff)
    body = next(b.text for b in _elements(context) if b.tag == "connected_records")
    assert "called-item" in body
    assert "later-quote" not in body


class _KnownRoom(Room):
    """A room whose roster was read and names one person."""

    async def scope(self) -> RoomView:
        return RoomView(available=True, people=(PersonRef(PERSON, "Fixture reader"),))


def _room_list(scenario: Scenario, *, assembler: PassAssembler | None = None, store=None):
    persons, policy = scenario.persons, scenario.policy
    lineage = LineagePolicy.from_policy(policy)
    rooms = {(room.platform, key): room if ROOM in room.ids or DM in room.ids
             else replace(room, persons=frozenset({PERSON, OTHER}))
             for room in lineage.rooms for key in room.ids}
    directory = PresenceReader(policy=policy, adapters={"signal": FakeAdapter(account="fixture")},
                               rosters={})
    room = _KnownRoom(platform="signal", conversation_id=ROOM, roster_source=None, persons=persons)
    turn = TurnDeps(store=store if store is not None else FakeRecordStore(), persons=persons,
                    conversation_id=ROOM, conversation_type="group", deliverer=SinkSender(),
                    metrics=Metrics(), room=room)
    mem = MemoryDeps(lineage=replace(lineage, rooms=tuple(rooms.values()), _by_id=rooms),
                     profile_reader=assembler if assembler is not None else _assembler(scenario))
    collabs = ToolCollaborators(memory=mem, conversation=ConversationDeps(rooms=directory),
                                runtime=RuntimeDeps(clock=lambda: NOW))
    tools = build_tools(deps=ToolDeps(turn=turn, collaborators=collabs))
    return next(t._tool_func for t in tools if t.tool_name == "room_list")


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_called_room_list_omits_forgotten_message_activity(
    scenario, clean_pg_url, pg_template, mode,
):
    # Activity must have been both sent and recorded before the turn's clock.
    later = AT + timedelta(minutes=45)
    await scenario.item("retained-local-activity", person=OTHER, created_at=AT.isoformat())
    await scenario.item("forgotten-room-activity", at=later, created_at=later.isoformat())
    await scenario.item("retained-other-activity", room=OTHER_ROOM, person=OTHER,
                        created_at=AT.isoformat())
    await scenario.item("late-arrival", created_at=(NOW + timedelta(minutes=1)).isoformat(),
                        person=OTHER)
    cut = await scenario.now()
    count = f"messages_last_{ROOM_ACTIVITY_WINDOW_HOURS}h"
    speakers = f"speakers_last_{ROOM_ACTIVITY_WINDOW_HOURS}h"

    async def activity(engine):
        result = await _room_list(scenario, store=SqlRecordStore(engine))()
        assert result["status"] == "ok"
        here = next(room for room in result["rooms"] if room["here"])
        other = next(room for room in result["rooms"] if not room["here"])
        return (here[count], here[speakers], here["last_message"]), other

    before, other = await activity(scenario.engine)
    assert before[:2] == (2, 2) and other[count] == 1
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=("forgotten-room-activity",), at=NOW,
    )
    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            restored = create_sql_engine(url)
            try:
                after, retained = await activity(restored)
            finally:
                await restored.dispose()
    else:
        after, retained = await activity(scenario.engine)
    assert after[:2] == (1, 1) and after[2] != before[2]
    assert retained == other


async def _trait(scenario: Scenario, key: str, subject: str, body: str, **fields) -> None:
    await scenario.claim(key, part="trait", exposure="external", content={"text": body}, **fields)
    await write_edge(scenario, key, subject, "about")
    await scenario.item(f"{key}-evidence")
    await write_edge(scenario, key, f"{key}-evidence", "cites")


@pytest.mark.parametrize(("delay", "expected"), [
    (6.0, {"status": "ok", "part": "trait", "summary": "Room observation"}),
    (13.0, {"status": "unavailable", "note": "This room's profile could not be checked."}),
], ids=["within-graph-budget", "over-graph-budget"])
async def test_room_list_bounds_profiles_to_the_graph_read_budget(
    scenario, delay, expected,
) -> None:
    await pointers(scenario)
    await _trait(scenario, "room-culture", "room-here", "Room observation")
    retrieval = CountedRetrieval(scenario)
    assembler = PassAssembler(
        reader(scenario), DelayedRetrieval(retrieval, delay * limits.LONGER))
    result = await _room_list(scenario, assembler=assembler)()
    assert result["status"] == "ok"
    assert len(retrieval.reads) == 1
    assert next(r["culture"] for r in result["rooms"] if r["here"]) == expected


async def test_room_list_reads_each_rooms_profile_in_the_turn_audience(scenario) -> None:
    await pointers(scenario)
    await _trait(scenario, "local-culture", "room-here", "Keeps its decisions brief.\nSecond line.")
    await _trait(scenario, "unit-culture", "unit-pointer", "This belongs to the unit.")

    room_list = _room_list(scenario)
    without = await room_list()
    assert all(r["culture"]["status"] == "nothing_found" and "summary" not in r["culture"]
               for r in without["rooms"] if not r["here"])

    await _trait(scenario, "sibling-culture", "room-other", "Keeps its meetings informal.")
    result = await room_list()
    assert result["status"] == "ok"
    assert [r["culture"] for r in result["rooms"] if r["here"]] == [
        {"status": "ok", "part": "trait", "summary": "Keeps its decisions brief."},
    ]
    assert {"status": "ok", "part": "trait", "summary": "Keeps its meetings informal."} in [
        r["culture"] for r in result["rooms"] if not r["here"]
    ]
    assert "This belongs to the unit." not in str(result)


async def test_room_list_culture_never_takes_a_claim_from_a_dm(scenario):
    await pointers(scenario)
    dm_origin = f"signal:{DM}"
    dm_lineage = Lineage.of({ROW: (message(dm_origin),)}).to_json()
    await scenario.item("dm-evidence", room=DM, dm=True, person=OTHER)
    await scenario.claim(
        "dm-uncited", part="trait", exposure="external", origin_room=dm_origin,
        content={"text": "Only the direct chat saw this."}, lineage=dm_lineage,
    )
    await write_edge(scenario, "dm-uncited", "room-here", "about")
    await write_edge(scenario, "dm-uncited", "dm-evidence", "cites")
    await _trait(scenario, "room-claim", "room-here", "Keeps its decisions brief.",
                 asserted_at=AT - timedelta(days=1))

    def here(result):
        return next(r["culture"] for r in result["rooms"] if r["here"])

    assert here(await _room_list(scenario)()) == {
        "status": "ok", "part": "trait", "summary": "Keeps its decisions brief.",
    }

    await scenario.claim(
        "dm-cited", part="trait", exposure="external", origin_room=dm_origin,
        content={"text": "Told in a direct chat."}, lineage=dm_lineage,
    )
    await write_edge(scenario, "dm-cited", "room-here", "about")
    await scenario.item("shared-evidence")
    await write_edge(scenario, "dm-cited", "shared-evidence", "cites")
    assert here(await _room_list(scenario)()) == {
        "status": "ok", "part": "trait", "summary": "Keeps its decisions brief.",
    }


async def test_room_list_culture_with_no_cited_claim_reads_as_nothing_found(scenario):
    await pointers(scenario)
    await scenario.claim("uncited", part="trait", exposure="external",
                         content={"text": "Nobody can see where this came from."})
    await write_edge(scenario, "uncited", "room-here", "about")

    result = await _room_list(scenario)()
    assert next(r["culture"] for r in result["rooms"] if r["here"]) == {
        "status": "nothing_found", "note": "No profile claims were found for this room.",
    }


async def test_room_list_reports_nothing_found_on_an_empty_graph(scenario) -> None:
    room_list = _room_list(scenario)
    result = await room_list()
    assert result["status"] == "ok" and result["rooms"]
    assert all(
        r["culture"]["status"] == "nothing_found" and "summary" not in r["culture"]
        for r in result["rooms"]
    )

    await pointers(scenario)
    await _trait(scenario, "local-culture", "room-here", "Keeps its decisions brief.")
    result = await room_list()
    assert [r["culture"] for r in result["rooms"] if r["here"]] == [
        {"status": "ok", "part": "trait", "summary": "Keeps its decisions brief."},
    ]


async def test_room_list_reports_missing_graph_schema_as_unavailable(scenario) -> None:
    room_list = _room_list(scenario)
    assert all(r["culture"]["status"] == "nothing_found" for r in (await room_list())["rooms"])

    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text('ALTER TABLE "claim" RENAME TO "fixture_removed_claim"'))
    try:
        result = await room_list()
        assert result["status"] == "ok" and result["rooms"]
        assert all(
            r["culture"]["status"] == "unavailable" and "summary" not in r["culture"]
            for r in result["rooms"]
        )
    finally:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.text('ALTER TABLE "fixture_removed_claim" RENAME TO "claim"'))


@pytest.mark.parametrize("show_nora", (True, False))
async def test_fire_prefill_uses_the_room_unit_person_and_nora_profiles(
    scenario, doctrine_store, show_nora,
) -> None:
    alias = "fixture-arriving-thread"
    here, sibling, dm = scenario.policy.conversations
    here = replace(here, ids=here.ids | {alias})
    sibling = replace(sibling, location=not show_nora)
    rooms = (here, sibling, dm)
    policy = replace(scenario.policy, conversations=rooms, _by_id={
        (room.platform, key): room for room in rooms for key in room.ids
    })
    scenario = replace(scenario, policy=policy)
    await pointers(scenario)
    for pointer, body in (
        ("room-here", "Room observation"), ("unit-pointer", "Unit observation"),
        ("person-here", "Person observation"), ("nora-pointer", "Nora observation"),
        ("person-other", "Unrelated person observation"),
    ):
        await _trait(scenario, f"trait-{pointer}", pointer, body)
    await scenario.claim("fixture-lesson", part="lesson")
    await write_edge(scenario, "fixture-lesson", "nora-pointer", "about")
    await intention(scenario, "fire-unit-standing", origin_room=None,
                    lineage=Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json())
    await scenario.claim("fire-room-situation", part="situation")
    await write_edge(scenario, "fire-room-situation", "room-here", "about")
    calls = []
    fire = _fire_path(
        doctrine_store=doctrine_store, persons=scenario.persons, metrics=Metrics(),
        runner=FakeAgentRunner(_send_turns("Done."), on_call=calls.append),
        policy=scenario.policy, clock=lambda: NOW,
        graph=EngagementGraph(
            IdentityAccess.for_files(scenario.persons, scenario.policy),
            assembler=_assembler(scenario),
        ),
    )
    outcome = await fire.speak(Event(
        "reminder", "signal", alias, "group", PERSON, "Fixture reminder",
        lambda _ref, _now: "A reminder is due.",
    ))
    assert outcome == "sent"
    (call,) = calls
    prefill = call["pre_fill"][0]["content"][0]["text"]
    for pointer, body in (
        ("room-here", "Room observation"), ("unit-pointer", "Unit observation"),
        ("person-here", "Person observation"),
    ):
        opening = f'<profile subject_id="{pointer}"'
        assert opening in prefill
        fragment = prefill.split(opening, 1)[1]
        assert body in fragment.split("</profile>", 1)[0]
    assert ('<profile subject_id="nora-pointer"' in prefill) is show_nora
    assert ("Nora observation" in prefill) is show_nora
    lesson = prefill.index("<lessons")
    assert "</lessons>" in prefill[lesson:]
    assert "fixture-lesson" in prefill[lesson:].split("</lessons>", 1)[0]
    assert lesson < prefill.index('<profile subject_id="room-here"') < prefill.index(
        '<profile subject_id="unit-pointer"'
    )
    assert "Unrelated person observation" not in prefill
    assert "<culture" not in prefill
    assert prefill.count("<intentions_and_situations") == 1
    standing = prefill.split("<intentions_and_situations", 1)[1]
    standing = standing.split("</intentions_and_situations>", 1)[0]
    assert "fire-unit-standing" in standing
    assert "fire-room-situation" in standing
    assert all(f"<{tag}" not in prefill for tag in ("memos", "notes"))


async def test_fire_prefill_keeps_profiles_after_the_standing_deadline(
    scenario, doctrine_store,
) -> None:
    await pointers(scenario)
    await _trait(scenario, "room-culture", "room-here", "Room observation")
    retrieval_clock = ControlledClock()
    retrieval = DelayedRetrieval(CountedRetrieval(scenario), 6.0, clock=retrieval_clock)
    calls = []
    fire = _fire_path(
        doctrine_store=doctrine_store, persons=scenario.persons, metrics=Metrics(),
        runner=FakeAgentRunner(_send_turns("Done."), on_call=calls.append),
        policy=scenario.policy,
        graph=EngagementGraph(
            IdentityAccess.for_files(scenario.persons, scenario.policy),
            assembler=PassAssembler(reader(scenario), retrieval),
            timeout=retrieval_clock.timeout,
        ),
        clock=lambda: NOW,
    )
    outcome = await fire.speak(Event(
        "reminder", "signal", ROOM, "group", PERSON, "Fixture reminder",
        lambda _ref, _now: "A reminder is due.",
    ))
    assert outcome == "sent"
    assert retrieval_clock.timeouts == 1
    (call,) = calls
    assert "Room observation" in call["pre_fill"][0]["content"][0]["text"]


async def test_wake_profile_requires_every_agenda_room_to_permit_the_claim(scenario):
    from nora.domain.lineage import LiveRoom
    from nora.memory import ReadingRoom
    from tests.infra.test_retrieval_scope import OTHER_ROOM, UNIT

    await pointers(scenario)
    scenario.policy = replace(scenario.policy, conversations=(rooms := tuple(
        replace(room, persons=frozenset({PERSON, OTHER})) if OTHER_ROOM in room.ids else room
        for room in scenario.policy.conversations)), _by_id={
            (room.platform, key): room for room in rooms for key in room.ids})
    await scenario.claim("public-profile", exposure="external", origin_room=f"signal:{OTHER_ROOM}")
    await scenario.claim("first-room-only", exposure="external", origin_room=f"signal:{ROOM}",
                         lineage=Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json())
    for claim in ("public-profile", "first-room-only"):
        await write_edge(scenario, claim, "nora-pointer", "about")

    subjects = {("nora", "nora"): "Nora"}
    first = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON})), expected_unit=UNIT)
    second = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})), expected_unit=UNIT)
    reader = _assembler(scenario)
    control = await reader.read_profiles(first, subjects, NOW)
    assert "first-room-only" in control["nora", "nora"].block().body.text

    scoped = await reader.read_profiles(first, subjects, NOW, audience_rooms=(second,))
    assert "public-profile" in scoped["nora", "nora"].block().body.text
    assert "first-room-only" not in scoped["nora", "nora"].block().body.text

    wrong = replace(second, expected_unit="nobody's unit")
    refused = await reader.read_profiles(first, subjects, NOW, audience_rooms=(wrong,))
    assert refused["nora", "nora"].profile.status == "unavailable"
    assert refused["nora", "nora"].block().body.text == ""


async def test_profile_has_complete_claim_coverage_despite_thousands_of_item_edges(scenario):
    import sqlalchemy as sa

    from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY

    await pointers(scenario)
    await scenario.item("item:profile-noise")
    edges = [f"generated-edge:{index}" for index in range(2500)]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": edge, "unit": UNIT, "kind": "edge", "table_name": "edge"} for edge in edges
        ])
        await conn.execute(sa.insert(EDGE), [
            {"id": edge, "unit": UNIT, "kind": "edge", "basis": "computed", "type": "about",
             "src_id": "item:profile-noise", "dst_id": "person-here", "state": "live",
             "exposure": "external", "writer": "SqlCognitiveGraph"} for edge in edges
        ])
    key = ("identity", PERSON)
    assembler = _assembler(scenario)
    profiles = await assembler.read_profiles(READ, {key: "Fixture reader"}, NOW)
    assert profiles[key].profile.status == "nothing_found"
    assert profiles[key].profile.cause is None
    assert all(not rows for _, rows in profiles[key].profile.parts)
    await scenario.claim("claim:positive-control", exposure="external")
    await write_edge(scenario, "claim:positive-control", "person-here", "about")
    profiles = await assembler.read_profiles(READ, {key: "Fixture reader"}, NOW)
    assert profiles[key].profile.status == "ok"
    assert "claim:positive-control" in str(profiles[key].block())


async def test_profile_uses_incoming_about_edges_to_probe_claims(scenario):
    import sqlalchemy as sa


    await pointers(scenario)
    await scenario.claim("claim:profile-about", exposure="external")
    await write_edge(scenario, "claim:profile-about", "person-here", "about")
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    engine = scenario.engine.sync_engine
    sa.event.listen(engine, "before_cursor_execute", capture)
    key = ("identity", PERSON)
    try:
        profiles = await _assembler(scenario).read_profiles(READ, {key: "Fixture reader"}, NOW)
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)
    assert "claim:profile-about" in str(profiles[key].block())
    # Every share of the claims comes from one look at those edges.
    assert sum("SELECT DISTINCT edge.src_id" in sql and "JOIN LATERAL" in sql
               for sql in statements) == 1


async def test_a_claim_is_not_read_through_a_revoked_edge(scenario):
    await pointers(scenario)
    for claim in ("claim:kept", "claim:cut-off"):
        await scenario.claim(claim, exposure="external")
        await write_edge(scenario, claim, "person-here", "about")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="edge", key_value="edge:about:claim:cut-off:person-here"))
    read = partial(scenario.service().read_claims, READ, bounds=BOUNDS,
                   concerns=frozenset(), as_of=None, now=NOW)
    assert [row.graph_id for row in (await read(("person-here",))).rows] == ["claim:kept"]
    # The claim itself may still be shown: only its way to the person is gone.
    await write_edge(scenario, "claim:cut-off", "person-other", "about")
    assert [row.graph_id for row in (await read(("person-other",))).rows] == ["claim:cut-off"]


async def test_situations_take_no_place_from_a_profile_or_the_lessons(scenario):
    data = await _called(scenario)
    for index in range(60):
        await scenario.claim(f"situation-{index}", part="situation", exposure="external")
        await write_edge(scenario, f"situation-{index}", "person-here", "about")
        await write_edge(scenario, f"situation-{index}", "room-here", "about")
    for claim, part, subject in (("lasting-fact", "fact", "person-here"),
                                 ("own-lesson", "lesson", "nora-pointer")):
        await scenario.claim(claim, part=part, exposure="external", asserted_at=AT)
        await write_edge(scenario, claim, subject, "about")
    blocks = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    assert "lasting-fact" in "".join(blocks.find("profiles").itertext())
    assert "own-lesson" in blocks.find("lessons").text
    # Only the block whose claims were cut says so.
    assert blocks.find("profiles").get("cause") is None
    assert blocks.find("lessons").get("cause") is None
    full = blocks.find("intentions_and_situations")
    assert "claims_rows" in full.get("limit") and full.get("status") is full.get("cause") is None


async def test_a_claim_whose_link_was_past_the_bound_is_not_merely_more_than_fits(scenario):
    """Its situations are read, and no block can tell whose they are: that is lost, not full."""
    data = await _called(scenario)
    for number in range(30):
        await scenario.item(f"item-{number}")
    for index in range(30):
        await scenario.claim(f"situation-{index}", part="situation", exposure="external")
        # The links are read in the order of their ids, and these come after all the others.
        await write_edge(scenario, f"situation-{index}", "room-here", "about", id=f"z-{index}")
        for number in range(30):
            await write_edge(scenario, f"situation-{index}", f"item-{number}", "cites")
    blocks = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    block = blocks.find("intentions_and_situations")
    assert not (block.text or "").strip()
    assert {"edges_limit", "claims_rows"} <= {*block.get("limit").split(", ")}
    assert (block.get("status"), block.get("cause")) == ("partial", "claim_links_unread")


async def test_one_persons_many_facts_leave_places_for_another(scenario):
    data = await _called(scenario)
    for index in range(60):
        await scenario.claim(f"many-{index}", exposure="external",
                             asserted_at=AT + timedelta(seconds=index + 1))
        await write_edge(scenario, f"many-{index}", "person-here", "about")
    await scenario.claim("others-only-fact", exposure="external", asserted_at=AT)
    await write_edge(scenario, "others-only-fact", "person-other", "about")
    blocks = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    assert "others-only-fact" in "".join(blocks.find("profiles").itertext())
    full = blocks.find("profiles")
    assert full.get("limit") == "claims_rows" and full.get("status") is full.get("cause") is None


async def test_an_old_fact_keeps_its_place_before_newer_habits(scenario):
    data = await _called(scenario)
    for subject, part, count in (("person-here", "trait", 40), ("nora-pointer", "trait", 40),
                                 ("person-here", "fact", 20)):
        for index in range(count):
            key = f"{subject}-{part}-{index}."
            await scenario.claim(key, part=part, exposure="external",
                                 asserted_at=AT + timedelta(seconds=index))
            await write_edge(scenario, key, subject, "about")
    blocks = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    shown = "".join(blocks.find("profiles").itertext())
    # Of forty places each subject's twenty newest facts come before its eleventh habit.
    assert "person-here-fact-0." in shown
    assert "person-here-trait-39." in shown and "nora-pointer-trait-39." in shown


async def test_lessons_and_learned_skills_take_no_place_from_each_other(scenario):
    data = await _called(scenario)
    for index in range(21):
        await scenario.claim(f"lesson-{index}", part="lesson", exposure="external",
                             asserted_at=AT + timedelta(seconds=index + 1))
        await write_edge(scenario, f"lesson-{index}", "nora-pointer", "about")
    for index in range(11):
        await scenario.claim(f"skill-{index}", part="skill", exposure="external", asserted_at=AT)
        await write_edge(scenario, f"skill-{index}", "nora-pointer", "about")
    wake = _elements(await _assembler(scenario).assemble("wake", WakeInput(()), (), SCOPE, NOW))
    assert "skill-0" in wake.find("lessons").text

    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.part == "lesson", CLAIM.c.id != "lesson-0").values(state="hidden"))
    called = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    # A conversation shows no skill, so skills that did not fit cut nothing it shows.
    assert "lesson-0" in called.find("lessons").text
    assert called.find("lessons").get("cause") is None


async def test_facts_leave_places_for_traits_and_a_persons_situations_for_the_rooms(scenario):
    data = await _called(scenario)
    for index in range(60):
        await scenario.claim(f"new-fact-{index}", exposure="external",
                             asserted_at=AT + timedelta(seconds=index + 1))
        await write_edge(scenario, f"new-fact-{index}", "person-here", "about")
        await scenario.claim(f"new-situation-{index}", part="situation", exposure="external",
                             asserted_at=AT + timedelta(seconds=index + 1))
        await write_edge(scenario, f"new-situation-{index}", "person-here", "about")
    await scenario.claim("old-trait", part="trait", exposure="external", asserted_at=AT)
    await write_edge(scenario, "old-trait", "person-here", "about")
    await scenario.claim("room-situation", part="situation", exposure="external", asserted_at=AT)
    await write_edge(scenario, "room-situation", "room-here", "about")
    blocks = _elements(await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW))
    assert "old-trait" in "".join(blocks.find("profiles").itertext())
    standing = blocks.find("intentions_and_situations")
    assert "room-situation" in standing.text and "claims_rows" not in standing.get("limit", "")
