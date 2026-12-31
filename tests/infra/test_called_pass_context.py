"""The called room floor and its graph IDs through the real Record and retrieval."""

import json
from dataclasses import replace
from datetime import timedelta
from xml.etree import ElementTree

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.prefill import engagement_floor
from nora.agent.room import Room
from nora.agent.whereis import circles_from_persons
from nora.domain.framing import TAG_HEADER
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.models import Quote
from nora.engagement.context import TranscriptInjection
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
    item_graph_id,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.memory import wire
from nora.memory.adapters.pass_assembly import PassAssembler
from nora.memory.app.act_scope import graph_handles
from nora.memory.app.retrieval import RetrievalService
from nora.obs.metrics import Metrics
from nora.persons import Life360Membership
from nora.policy import Policy
from nora.testing import FakeRosterSource
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers, reader
from tests.infra.test_pass_assembly import (
    CountedRetrieval,
    _assembler,
    _called,
    _counted,
    _elements,
    _floor,
)
from tests.infra.test_retrieval_scope import (
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    SPOKEN,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_gatherings import _taken_back_stay
from tests.unit.test_engagement_pipeline import _msg, _request

scenario = scope_scenario

# The entity a stored message registers for its room.
ROOM_ENTITY = pointer_id(UNIT, "room", ROOM)


def elements(rendered):
    for raw in ('{"', "is_nora", "sender_name", "exposure=internal", "distance=0", "edges="):
        assert raw not in rendered
    return ElementTree.fromstring(f"<context>{rendered}</context>")  # noqa: S314


def message_graph_ids(scenario, access):
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return wire.message_graph_ids(scenario.engine, access, lineage)


async def _prompt(graph, ctx, row, now, *, unit=UNIT, catalogue="", room=None):
    floor = engagement_floor(
        ctx, display_name="Nora", tagger_name="Fixture reader",
        context_window=10, now=now, catalogue=catalogue,
    )
    pre, tag, shown = await graph.prompt(
        "called", ctx, floor=floor, unit=unit, display_name="Nora",
        now=now, header=TAG_HEADER, row_id=row, room=room,
    )
    assert [m["role"] for m in pre] == ["user", "assistant"]
    context = pre[0]["content"][0]["text"]
    assert context.endswith("</why_you_are_here>") and tag.startswith("<message_to_consider ")
    return pre, context + "\n" + tag, shown


@pytest.fixture
async def called(scenario):
    return await build_called_context(scenario)


async def build_called_context(scenario, *, clock=None, stored_row=None):
    if stored_row is None:
        await pointers(scenario)
        await scenario.claim("sender-claim", content={"text": "Generated sender fact"})
        await scenario.claim("room-claim", content={"text": "Generated room fact"})
        await write_edge(scenario, "sender-claim", "person-here", "about")
    inbound = _msg(ROOM)
    index = {**scenario.persons.index, ("signal", inbound.sender_id): PERSON}
    persons = replace(scenario.persons, index=index)
    access = IdentityAccess.for_files(persons, scenario.policy)
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, persons),
        RuntimeRevisions({}, scenario.policy, persons),
        clock=(lambda: clock) if clock is not None else None,
    )
    records = SqlRecordStore(scenario.engine, registration=registration)
    now = clock if clock is not None else await scenario.now()
    timestamp = int((now - timedelta(seconds=3)).timestamp() * 1000)
    parent = replace(inbound, timestamp=timestamp, body="A recorded question")
    msg = replace(inbound, timestamp=timestamp + 1, body="An addressing message",
                  quote=Quote(quoted_ts=timestamp, author_id=parent.sender_id,
                              text="Untrusted quoted copy"))
    if stored_row is None:
        await records.append(message=parent, person_id=PERSON)
        stored_row = await records.append(message=msg, person_id=PERSON)
        await write_edge(scenario, "room-claim", ROOM_ENTITY, "about")
    assembler = TranscriptInjection(
        record_store=records, persons=persons, context_window=10,
        metrics=Metrics(), policy=scenario.policy, access=access,
    )
    ctx = await assembler.assemble(request=_request(msg))
    return access, ctx, stored_row, clock if clock is not None else await scenario.now()


async def test_called_presents_the_floor_and_scoped_profiles_in_assembled_order(scenario, called):
    access, ctx, row, now = called
    assembler, retrieval = _counted(scenario)
    graph = EngagementGraph(access, message_graph_ids(scenario, access), assembler)

    _, rendered, shown = await _prompt(
        graph, ctx, row, now, catalogue="- graph_read: Read a row.",
    )

    blocks = elements(rendered)
    assert [b.tag for b in blocks] == [
        "tool_catalogue", "rooms", "members", "lessons", "profiles",
        "intentions_and_situations", "connected_records",
        "what_you_can_read", "presence", "transcript", "quoted_message", "clock",
        "why_you_are_here", "message_to_consider",
    ]
    assert blocks[-1].get("sender_id") == PERSON
    profiles = {
        profile.get("subject_id"): profile.text or "" for profile in blocks.find("profiles")
    }
    assert "Generated room fact" in profiles[graph_handles({ROOM_ENTITY})[ROOM_ENTITY]]
    assert "Generated sender fact" in profiles["person-here"]
    assert {"sender-claim", "room-claim", item_graph_id("messages", (row,), UNIT)} <= shown
    assert blocks.find("quoted_message").text.strip() == "A recorded question"
    assert len(retrieval.reads) == 1


async def test_called_anchor_failure_leaves_the_floor_and_names_the_cause(scenario, called):
    access, ctx, row, now = called
    assembler, retrieval = _counted(scenario)
    ids = message_graph_ids(scenario, access)

    class BrokenIds:
        async def read(self, room, unit, wanted):
            if row in wanted:
                raise OSError("Generated anchor read failure")
            return await ids.read(room, unit, wanted)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, BrokenIds(), assembler), ctx, row, now,
    )

    blocks = elements(rendered)
    assert blocks.find("message_to_consider").text.strip() == "An addressing message"
    assert "A recorded question" in blocks.find("quoted_message").text
    presentations = [
        b for b in blocks if b.tag.startswith("graph_") or b.tag == "connected_records"
    ]
    assert presentations
    assert all(b.get("status") == "unavailable"
               and b.get("cause") == "message_anchor_read_failed" for b in presentations)
    assert not shown
    assert retrieval.reads == []


async def test_a_room_without_a_unit_does_not_read_message_graph_ids(scenario, called):
    access, ctx, row, now = called
    assembler, retrieval = _counted(scenario)
    reads = []
    real_ids = message_graph_ids(scenario, access)

    class CountedIds:
        async def read(self, room, unit, ids):
            reads.append((room, unit, ids))
            return await real_ids.read(room, unit, ids)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, CountedIds(), assembler), ctx, row, now, unit=None,
    )

    blocks = elements(rendered)
    assert blocks.find("intentions_and_situations").get("cause") == "reading_room_unavailable"
    assert blocks.find("message_to_consider").text.strip() == "An addressing message"
    assert not shown and not reads and not retrieval.reads


async def test_a_called_pass_carries_the_graph_lesson_and_no_legacy_block(scenario, called):
    access, ctx, row, now = called
    await scenario.claim("fixture-lesson", part="lesson")
    await write_edge(scenario, "fixture-lesson", "nora-pointer", "about")
    assembler, _retrieval = _counted(scenario)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    lessons = elements(rendered).findall("lessons")
    assert len(lessons) == 1 and "fixture-lesson" in (lessons[0].text or "")
    assert "fixture-lesson" in shown


async def test_called_uses_standing_and_keeps_room_situations(scenario, called):
    access, ctx, row, now = called
    await intention(scenario, "unit-standing", origin_room=None, lineage=SPOKEN, asserted_at=now)
    await scenario.claim("room-situation", part="situation", asserted_at=now)
    await write_edge(scenario, "room-situation", ROOM_ENTITY, "about")
    assembler, _retrieval = _counted(scenario)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    blocks = elements(rendered)
    standing = blocks.findall("intentions_and_situations")
    assert len(standing) == 1
    assert "unit-standing" in standing[0].text
    assert "room-situation" in standing[0].text
    assert {"unit-standing", "room-situation"} <= shown
    assert not {"notes", "memos"} & {block.tag for block in blocks}


async def test_called_standing_omits_another_units_intentions(scenario, called):
    access, ctx, row, now = called
    await intention(scenario, "visible-standing", origin_room=None, lineage=SPOKEN, asserted_at=now)
    await intention(scenario, "unreadable-standing", origin_room=None, asserted_at=now,
                    unit="different-unit")
    assembler, _retrieval = _counted(scenario)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    assert "visible-standing" in elements(rendered).find("intentions_and_situations").text
    assert "unreadable-standing" not in rendered
    assert "unreadable-standing" not in shown


async def test_identical_engagement_inputs_render_identical_bytes(scenario, called):
    from tests.unit.test_tool_surface import _surface

    access, ctx, row, now = called
    graph = EngagementGraph(access, message_graph_ids(scenario, access), _counted(scenario)[0])

    async def render():
        surface = _surface(engagement=True, defer=True)
        pre, prompt, shown = await _prompt(graph, ctx, row, now, catalogue=surface.prompt_catalogue)
        assert shown and surface.prompt_catalogue and surface.tools
        specs = [tool.tool_spec for tool in surface.tools]
        return json.dumps([pre, prompt, specs], ensure_ascii=False).encode()

    assert await render() == await render()


async def test_a_different_stimulus_reuses_every_byte_before_the_clock(scenario, called):
    access, ctx, row, now = called
    graph = EngagementGraph(access, message_graph_ids(scenario, access), _counted(scenario)[0])
    # Both requests leave the graph evidence unchanged. A new search hit changes
    # the input and must still appear, even when it costs a cache miss.
    ctx = replace(ctx, message=replace(ctx.message, body="Summarise."))
    changed = replace(ctx, message=replace(ctx.message, body="Explain."))
    _, original, shown = await _prompt(graph, ctx, row, now)
    _, second, _ = await _prompt(graph, changed, row, now)
    assert shown and original != second and "Explain." in second and "Summarise." in original
    prefix, clock, _ = original.encode().partition(b"<clock>")
    assert clock and b"<transcript " in prefix and b"<connected_records " in prefix
    assert second.encode().partition(clock)[0] == prefix

    # A later call must not age unchanged evidence in the cached prefix.
    _, later, _ = await _prompt(graph, changed, row, now + timedelta(minutes=10))
    assert later != second and later.encode().partition(clock)[0] == prefix


@pytest.mark.parametrize("origin", [ROOM, DM])
async def test_a_learned_skill_reaches_a_conversation_only_through_its_catalogue(
    scenario, called, origin,
):
    """Skills are claims about nora, which every engagement pass walks from; their bodies must
    not arrive in any block, so a skill grounded in a direct room never shows in a group."""
    access, ctx, row, now = called
    body = "Generated skill step: fetch the private feed."
    await scenario.claim("learned-skill", part="skill", origin_room=origin, content={
        "name": "rain-report", "when_to_load": "Someone asks about rain.", "body": body,
        "tools": ["web_fetch"],
    })
    await write_edge(scenario, "learned-skill", "nora-pointer", "about")
    walked: list[str] = []

    class Walk(RetrievalService):
        async def retrieve(self, *args, **kwargs):
            result = await super().retrieve(*args, **kwargs)
            walked.extend(row.graph_id for row in result.rows)
            return result

    assembler = PassAssembler(reader(scenario), Walk(CountedRetrieval(scenario),
                                                     FakeQueryEmbedder()))

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    assert body not in rendered and "rain-report" not in rendered
    assert "learned-skill" not in shown
    assert walked and "learned-skill" not in walked  # the walk does not step onto it either


async def test_a_belief_that_cites_a_taken_back_stay_does_not_cost_a_reply_its_memory(scenario):
    # Location reaches a prefill only where the room allows it and who is there is looked up.
    scenario.policy = Policy(tuple(
        replace(room, location=True) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "fixture-circle"),
    ))
    access, ctx, row, now = await build_called_context(scenario)
    stay = await _taken_back_stay(scenario)
    await write_edge(scenario, "sender-claim", stay, "cites")
    lineage = LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles_from_persons(scenario.persons))
    assembler = wire.pass_assembler(
        scenario.engine, access, lineage, FakeQueryEmbedder(), None)

    roster = FakeRosterSource(groups={ROOM: (frozenset({ctx.message.sender_id}),)})

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now, room=Room(
            platform="signal", conversation_id=ROOM, roster_source=roster, access=access),
    )

    blocks = elements(rendered)
    profiles = "".join(blocks.find("profiles").itertext())
    assert "Generated sender fact" in profiles and "Generated room fact" in profiles
    assert item_graph_id("messages", (row,), UNIT) in shown and stay not in shown
    for name in ("lessons", "profiles", "intentions_and_situations", "connected_records"):
        block = blocks.find(name)
        assert (block.get("status"), block.get("cause")) == ("partial", "aggregate_input_revoked")
    assert stay not in rendered


@pytest.mark.parametrize(("source_people", "told"), [({PERSON, OTHER}, True), ({OTHER}, False)])
async def test_a_profile_tells_what_another_room_of_everyone_here_said(
    scenario, source_people, told,
):
    people = {ROOM: frozenset({PERSON}), OTHER_ROOM: frozenset(source_people)}
    scenario.policy = Policy(tuple(
        replace(room, persons=people.get(room.primary_id, room.persons))
        for room in scenario.policy.rooms()))
    access, ctx, row, now = await build_called_context(scenario)
    # The members are listed already, as in every room whose people are named.
    ctx = replace(ctx, room_members=await access.room_refs("signal", ROOM))
    assert ctx.room_members
    await scenario.claim("other-room-fact", exposure="external", lineage=Lineage.of(
        {ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json(), origin_room=f"signal:{OTHER_ROOM}")
    await write_edge(scenario, "other-room-fact", "person-here", "about")
    assembler = wire.pass_assembler(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        FakeQueryEmbedder(), None)
    roster = FakeRosterSource(groups={ROOM: (frozenset({ctx.message.sender_id}),)})

    _, rendered, _ = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now, room=Room(
            platform="signal", conversation_id=ROOM, roster_source=roster, access=access),
    )

    profiles = "".join(elements(rendered).find("profiles").itertext())
    assert "Generated sender fact" in profiles
    assert ("other-room-fact" in profiles) is told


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
