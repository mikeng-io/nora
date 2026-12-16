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
from nora.domain.framing import TAG_HEADER
from nora.domain.models import Quote
from nora.engagement.context import TranscriptInjection
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
    item_graph_id,
)
from nora.memory import ActAuthority, act_pass, seed_pass_shown, wire
from nora.memory.app.act_scope import graph_handles, pass_exclusions
from nora.memory.app.admission import Stored
from nora.memory.domain.admission_proposals import Condition, CreateIntention, Scope
from nora.obs.metrics import Metrics
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers
from tests.infra.test_pass_assembly import _counted
from tests.infra.test_pass_leftovers import CONTEXT
from tests.infra.test_retrieval_scope import OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_room_busy import service as admission
from tests.infra.test_room_busy import slots
from tests.infra.test_situation_staleness import intention
from tests.unit.test_engagement_pipeline import _msg, _request

scenario = scope_scenario

# The entity a stored message registers for its room.
ROOM_ENTITY = pointer_id(UNIT, "room", ROOM)


def elements(rendered):
    return ElementTree.fromstring(f"<context>{rendered}</context>")  # noqa: S314


def message_graph_ids(scenario, access):
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return wire.message_graph_ids(scenario.engine, access, lineage)


async def _prompt(graph, ctx, row, now, *, unit=UNIT, catalogue=""):
    floor = engagement_floor(
        ctx, display_name="Nora", tagger_name="Fixture reader",
        context_window=10, now=now, catalogue=catalogue,
    )
    pre, tag, shown, _ = await graph.prompt(
        "called", ctx, floor=floor, unit=unit, display_name="Nora",
        now=now, header=TAG_HEADER, row_id=row,
    )
    assert [m["role"] for m in pre] == ["user", "assistant"]
    context = pre[0]["content"][0]["text"]
    assert context.endswith("</context_header>") and tag.startswith("<tag_message ")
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
        audit=records, persons=persons, context_window=10,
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
        "tool_catalogue", "members", "lessons", "profiles", "standing", "related",
        "presence", "transcript", "replying_to", "clock", "context_header", "tag_message",
    ]
    assert blocks[-1].get("author_id") == PERSON
    profiles = {profile.get("of"): profile.text or "" for profile in blocks.find("profiles")}
    assert "Generated room fact" in profiles[graph_handles({ROOM_ENTITY})[ROOM_ENTITY]]
    assert "Generated sender fact" in profiles["person-here"]
    assert {"sender-claim", "room-claim", item_graph_id("messages", (row,), UNIT)} <= shown
    assert blocks.find("replying_to").text.strip() == "A recorded question"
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
    assert blocks.find("tag_message").text.strip() == "An addressing message"
    assert "A recorded question" in blocks.find("replying_to").text
    presentations = [b for b in blocks if b.tag.startswith("graph_") or b.tag == "related"]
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
    assert blocks.find("standing").get("cause") == "reading_room_unavailable"
    assert blocks.find("tag_message").text.strip() == "An addressing message"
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
    await intention(scenario, "unit-standing", origin_room=None, asserted_at=now)
    await scenario.claim("room-situation", part="situation", asserted_at=now)
    await write_edge(scenario, "room-situation", ROOM_ENTITY, "about")
    assembler, _retrieval = _counted(scenario)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    blocks = elements(rendered)
    standing = blocks.findall("standing")
    assert len(standing) == 1
    assert "unit-standing" in standing[0].text
    assert "room-situation" in standing[0].text
    assert {"unit-standing", "room-situation"} <= shown
    assert not {"notes", "memos"} & {block.tag for block in blocks}


@pytest.mark.parametrize("scope", [
    {"unit": "different-unit"},
    {"excluded_identities": [PERSON]},
], ids=["unit-boundary", "excluded-identity"])
async def test_called_standing_omits_unreadable_unit_intentions(scenario, called, scope):
    access, ctx, row, now = called
    await intention(scenario, "visible-standing", origin_room=None, asserted_at=now)
    await intention(scenario, "unreadable-standing", origin_room=None, asserted_at=now, **scope)
    assembler, _retrieval = _counted(scenario)

    _, rendered, shown = await _prompt(
        EngagementGraph(access, message_graph_ids(scenario, access), assembler),
        ctx, row, now,
    )

    assert "visible-standing" in elements(rendered).find("standing").text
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
    prefix, clock, _ = original.encode().partition(b"<clock ")
    assert clock and b"<transcript " in prefix and b"<related " in prefix
    assert second.encode().partition(clock)[0] == prefix

    # A later call must not age unchanged evidence in the cached prefix.
    _, later, _ = await _prompt(graph, changed, row, now + timedelta(minutes=10))
    assert later != second and later.encode().partition(clock)[0] == prefix


async def test_a_called_pass_writes_exclude_whoever_its_shown_rows_exclude(scenario):
    access, ctx, row, now = await build_called_context(scenario)
    await scenario.claim("withheld-room-claim", excluded_identities=[OTHER],
                         content={"text": "Generated withheld fact"})
    await write_edge(scenario, "withheld-room-claim", ROOM_ENTITY, "about")
    assembler, _ = _counted(scenario)
    graph = EngagementGraph(access, message_graph_ids(scenario, access), assembler)
    floor = engagement_floor(ctx, display_name="Nora", tagger_name="Fixture reader",
                             context_window=10, now=now, catalogue="")
    *_, shown, excluded = await graph.prompt(
        "called", ctx, floor=floor, unit=UNIT, display_name="Nora", now=now,
        header=TAG_HEADER, row_id=row,
    )
    assert "withheld-room-claim" in shown
    item = item_graph_id("messages", (row,), UNIT)
    proposal = CreateIntention(
        content="Follow up on the called request.", id="called-intention", basis="committed",
        owner="nora", owed_to=PERSON, form="achieve",
        condition=Condition("act_event", {"own_delivery": True}),
        scope=Scope(UNIT), citations=(item,),
    )
    with act_pass(ActAuthority(UNIT, pass_context=CONTEXT)):
        seed_pass_shown(shown, excluded)
        written = await admission(scenario, slots(scenario)).admit((proposal,), CONTEXT, shown)
    assert written.outcomes == (Stored("called-intention"),)
    stored = (await _rows(scenario.engine, INTENTION))["called-intention"]
    assert OTHER in stored["excluded_identities"]


async def test_a_transcript_search_seeds_the_exclusions_of_the_lines_it_read(scenario):
    await scenario.item("withheld-line", "Generated marker line", excluded_identities=[OTHER])
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    graph = wire.graph_read_tools(scenario.engine, access, lineage, None, None)
    room = Room(platform="signal", conversation_id=ROOM, roster_source=None, access=access)
    with act_pass(ActAuthority(UNIT, pass_context=CONTEXT)):
        result = await graph.transcript_history(
            room, ROOM, SCOPE, NOW, "marker", self_name="Nora",
        )
        assert result["said_by"]
        assert OTHER in pass_exclusions(CONTEXT)
