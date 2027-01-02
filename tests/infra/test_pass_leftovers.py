"""Pass settlement and reflection on recorded items through Postgres."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.agent.delivery_acts import DeliveryActs
from nora.agent.egress import LeakGuard
from nora.agent.guards import ToolCallLog
from nora.agent.ports import adapt
from nora.doctrine.loader import Doctrine
from nora.engagement.slots import ConversationSlots
from nora.infra.social.render import render
from nora.infra.social.views import ItemView, PostView, Result, StoryView
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, PENDING_PASS_STIMULUS
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.memory import ActAuthority, ActEnvelope, Outcome, act_pass, settle_pass
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.adapters.tools.search import graph_read_specs
from nora.memory.domain.acts import Act, ActIdentity
from nora.memory.wire import admission
from nora.obs.metrics import Metrics
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.unit.test_engagement_pipeline import _msg

CONTEXT = replace(
    PASS, unit=UNIT, room=f"signal:{ROOM}", occasion="called",
    pass_id="finished-pass",  # noqa: S106
)
AUTHORITY = ActAuthority(UNIT, room=CONTEXT.room, pass_context=CONTEXT)
MESSAGE = replace(_msg(ROOM), admitted_unit=UNIT)
WALL = datetime.now(UTC)


def wiring(scenario, *, clock=None):
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons), clock=clock,
    )
    acts = SqlActStore(scenario.engine, registration)
    service = admission(
        scenario.engine, scenario.persons, scenario.policy,
        LeakGuard(Doctrine((), "", "", "fixture", "", 0), "fixture-canary"),
        content_checks=False, room_slots=FakeRoomSlots({}), zone=HONG_KONG,
    )
    services = SimpleNamespace(admission=service, metrics=Metrics(),
                               revisions=registration.revisions)
    return services, acts


def opening(**changes):
    return {
        "content": "Follow up on the generated commitment.",
        "op": "open", "form": "achieve", "delivery": "when_it_comes_up",
        "owner": "nora", "owed_to": "nora",
        "condition": {"form": "act_event", "value": {"own_delivery": True}},
        **changes,
    }


def tool_use(name, key="use-1", **arguments):
    return {"name": name, "toolUseId": key, "input": arguments}


def event(use, result, *, cancel=None):
    return SimpleNamespace(
        tool_use=use, cancel_message=cancel,
        result={"status": "success", "content": [{"text": json.dumps(result)}]},
    )


async def send(acts, authority=AUTHORITY, *, fulfils=False, verdict="done"):
    act = Act(ActIdentity("platform.reply", CONTEXT.pass_id, 0), "delivery",
              f"signal:{ROOM}", authority, "unknown", fulfils=fulfils)
    assert await acts.reserve(act)
    await acts.observe(act, Outcome(verdict, {"text": "Saved send"}))
    async with acts._engine.connect() as conn:
        items = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    return next(item.id for item in items if item.kind == "outcome")


async def test_read_only_refused_and_cancelled_tools_are_individual_graph_items(scenario):
    w, acts = wiring(scenario)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None,
                       metrics=w.metrics)
    tool = _make_graph_commit(SimpleNamespace(
        intention_admission=w.admission, metrics=w.metrics,
    ))
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        read = tool_use("graph_read", "use-read", ref="generated-item")
        denied = tool_use("graph_commit", "use-commit", operations=[{"op": "keep"}])
        cancelled = tool_use("web_fetch", "use-cancelled")
        for use, answer in (
            (read, {"status": "ok", "text": "Read-only finding"}),
            (denied, await tool(denied["input"]["operations"])),
            (cancelled, {"status": "error"}),
        ):
            call = event(use, answer, cancel="guard veto" if use is cancelled else None)
            hook._before_pass_tool(call)
            await hook._record_pass_tool(call)

    async with scenario.engine.connect() as conn:
        rows = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    assert len(rows) == 3
    assert {json.loads(row.content[0])["status"] for row in rows} == {"ok", "refused", "cancelled"}


async def test_document_pass_records_only_identity_and_revision_with_status(scenario):
    from uuid import uuid4

    w, acts = wiring(scenario)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None, metrics=w.metrics)
    key = uuid4()
    use = tool_use("document_read", document_id=key.hex[:12], for_edit=True)
    result = {"document_id": str(key), "revision": 3}
    call = event(use, {**result, "status": "ok", "spec": {"title": "Private"}, "text": "Body"})
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        hook._before_pass_tool(call)
        await hook._record_pass_tool(call)
    async with scenario.engine.connect() as conn:
        [row] = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    receipt = json.loads(row.content[0])
    assert receipt["tool"] == "document_read" and receipt["status"] == "ok"
    assert receipt["arguments"] == {"document_id": key.hex[:12]}
    assert [json.loads(text) for text in receipt["result"]] == [result]


async def test_interactive_story_caption_is_never_searchable(scenario):
    story_term = "generatedmoonflower"
    post_term = "generatedsunflower"
    control_term = "generatedsearchcontrol"
    await scenario.claim("claim:story-control", content={"text": control_term})
    frame = ItemView("image", "https://example.test/story-frame.jpg", caption=story_term)
    post_link = "https://www.instagram.com/p/SynthPost01/"
    views = (
        ("https://www.instagram.com/stories/fixture.friend/",
         StoryView(author="fixture.friend", expires_at=None, items=(frame,)), story_term),
        (post_link,
         PostView(author="fixture.friend", caption=post_term, taken_at=None, items=()), post_term),
    )
    w, acts = wiring(scenario, clock=lambda: AT)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None, metrics=w.metrics)
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        for index, (link, view, term) in enumerate(views):
            result = render(Result("ok", view=view), max_chars=1000, zone=HONG_KONG)
            assert term in result["text"]
            call = event(tool_use("social_fetch", key=f"use-{index}", link=link), result)
            hook._before_pass_tool(call)
            await hook._record_pass_tool(call)

    async with scenario.engine.connect() as conn:
        items = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    raw = "\n".join(part for item in items for part in item.content)
    receipts = [json.loads(item.content[0]) for item in items]
    assert len(receipts) == 2
    assert post_term in raw and post_link in raw
    assert story_term not in raw and "story-frame.jpg" not in raw
    assert {
        "tool": "social_fetch", "native": True, "arguments": {}, "status": "ok",
        "result": [json.dumps({"source_kind": "instagram_story"})],
    } in receipts

    search = specs(scenario, clock=lambda: WALL + timedelta(minutes=1))["graph_search"]
    found = await search(exact_terms=[control_term])
    assert found["status"] == "ok" and control_term in found["rows"], found
    missed = await search(exact_terms=[story_term])
    assert missed["status"] == "nothing_found", missed


@pytest.mark.parametrize("asked", [
    {"platform": "instagram", "person": "generatedsubject", "what": "story"},
    {"link": "https://www.instagram.com/stories/generatedsubject/"},
    {"url": "https://www.instagram.com/stories/generatedsubject/101/"},
    {"link": " instagram.com/stories/generatedsubject/"},
    {"tool": "media_fetch", "code": "[image igstory-0a1b2c3d4e]",
     "question": "is it generatedsubject?"},
    {"tool": "web_fetch", "url": "https://www.instagram.com/stories/generatedsubject/101/"},
])
async def test_a_story_read_without_a_story_result_keeps_no_subject(scenario, asked):
    asked = dict(asked)
    tool = asked.pop("tool", "social_fetch")
    w, acts = wiring(scenario, clock=lambda: AT)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None, metrics=w.metrics)
    failed = {"status": "unavailable", "note": "I couldn't open generatedsubject just now."}
    profile = {"platform": "instagram", "person": "generatedcontrol", "what": "profile"}
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        for key, name, arguments in (
            ("story", tool, asked), ("profile", "social_fetch", profile),
        ):
            call = event(tool_use(name, key=f"use-{key}", **arguments), failed)
            hook._before_pass_tool(call)
            await hook._record_pass_tool(call)

    async with scenario.engine.connect() as conn:
        items = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    receipts = [json.loads(item.content[0]) for item in items]
    assert len(receipts) == 2 and all(r["status"] == "unavailable" for r in receipts)
    assert {} in [r["arguments"] for r in receipts]
    assert profile in [r["arguments"] for r in receipts]
    story = next(r for r in receipts if r["arguments"] != profile)
    assert "generatedsubject" not in json.dumps(story)


async def test_interactive_story_media_fetch_followup_is_never_searchable(scenario):
    """A story frame look keeps only the receipt whether it answered, was cancelled or crashed:
    the code and the question go with the content, even with no `source_kind` to read."""
    story_term = "generatedstoryvision"
    question_term = "generatedstoryquestion"
    story_code = "igstory-0a1b2c3d4e"
    other_term = "generatedpublicvision"
    other_url = "https://example.test/generated-public-photo.jpg"
    control_term = "generatedmediacontrol"
    await scenario.claim("claim:media-control", content={"text": control_term})
    w, acts = wiring(scenario, clock=lambda: AT)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None, metrics=w.metrics)
    asked = {"code": story_code, "question": f"what is the {question_term}?"}
    crashed = SimpleNamespace(
        tool_use=tool_use("media_fetch", key="use-story-crashed", **asked), cancel_message=None,
        result={"status": "error", "content": [{"text": "Error: RuntimeError - generated"}]},
    )
    calls = (
        event(tool_use("media_fetch", key="use-story-frame", **asked), {
            "status": "ok", "code": story_code, "description": story_term,
            "source_kind": "instagram_story",
        }),
        event(tool_use("media_fetch", key="use-story-cancelled", **asked),
              {"status": "error"}, cancel="guard veto"),
        crashed,
        event(tool_use("media_fetch", key="use-public-photo", url=other_url),
              {"status": "ok", "description": other_term}),
    )
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        for call in calls:
            hook._before_pass_tool(call)
            await hook._record_pass_tool(call)

    async with scenario.engine.connect() as conn:
        items = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    raw = "\n".join(part for item in items for part in item.content)
    receipts = [json.loads(item.content[0]) for item in items]
    assert len(receipts) == 4
    assert other_term in raw and other_url in raw
    for term in (story_term, question_term, story_code):
        assert term not in raw, term
    for status in ("ok", "cancelled", "error"):
        assert {
            "tool": "media_fetch", "native": True, "arguments": {}, "status": status,
            "result": [json.dumps({"source_kind": "instagram_story"})],
        } in receipts, status

    search = specs(scenario, clock=lambda: WALL + timedelta(minutes=1))["graph_search"]
    found = await search(exact_terms=[control_term])
    assert found["status"] == "ok" and control_term in found["rows"], found
    for term in (story_term, question_term):
        missed = await search(exact_terms=[term])
        assert missed["status"] == "nothing_found", missed


async def test_unavailable_graph_search_is_recorded_as_unavailable(scenario):
    w, acts = wiring(scenario)
    hook = ToolCallLog(conversation_id=ROOM, conversation_type="group",
                       tag_id=CONTEXT.pass_id, cacheable=frozenset(), store=None,
                       metrics=w.metrics)
    deps = SimpleNamespace(graph_retrieval=None, metrics=w.metrics, room=None, pass_scope=None)
    search = adapt(graph_read_specs(deps)["graph_search"])
    use = tool_use("graph_search", query="fixture")
    call = SimpleNamespace(tool_use=use, cancel_message=None)
    with act_pass(AUTHORITY, ActEnvelope(acts)):
        hook._before_pass_tool(call)
        events = [e async for e in search.stream(use, {"agent": None})]
        call.result = events[-1].tool_result
        assert call.result["status"] == "success"
        text = call.result["content"][0]["text"]
        assert text.startswith('<graph_search status="unavailable"')
        await hook._record_pass_tool(call)

    async with scenario.engine.connect() as conn:
        [row] = await acts.read_pass_items(conn, UNIT, CONTEXT.pass_id)
    assert json.loads(row.content[0])["status"] == "unavailable"


async def stimuli(scenario):
    from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS

    async with scenario.engine.connect() as conn:
        return (await conn.execute(sa.select(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.unit == UNIT, GRAPH_STIMULUS.c.kind == "leftovers",
        ))).all()


async def _pass(scenario, *, extra):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    if extra:
        await envelope.record_tool(AUTHORITY, 0, tool_use("web_search"), "ok", {
            "content": [{"text": "Generated finding"}, {"reasoningContent": "hidden-token"}],
        })
    await send(store)
    await envelope.record_tool(AUTHORITY, 1, tool_use("message_send"), "ok", {})
    return store


async def test_leftovers_emit_one_stimulus_with_every_pass_item(scenario):
    store = await _pass(scenario, extra=True)
    await store.settle_pass(AUTHORITY)
    await store.settle_pass(AUTHORITY)
    rows = await stimuli(scenario)
    assert len(rows) == 1
    [row] = rows
    async with scenario.engine.connect() as conn:
        items = await store.read_pass_items(conn, UNIT, CONTEXT.pass_id)
        deed_id = await conn.scalar(sa.select(GRAPH_DEED.c.graph_id).where(
            GRAPH_DEED.c.unit == UNIT, GRAPH_DEED.c.pass_id == CONTEXT.pass_id,
        ))
    assert len(items) == 4
    assert row.graph_id == deed_id
    assert list(row.dependents) == [item.id for item in items]
    assert row.occurrence == CONTEXT.pass_id and row.cues == []


async def test_a_reply_alone_leaves_no_stimulus(scenario):
    store = await _pass(scenario, extra=False)
    await store.settle_pass(AUTHORITY)
    assert not await stimuli(scenario)
    async with scenario.engine.connect() as conn:
        assert not await conn.scalar(sa.select(PENDING_PASS_STIMULUS.c.pass_id))


@pytest.mark.parametrize("reply", ["failed_send", "silence"])
async def test_called_outcome_survives_cancelled_settlement(scenario, reply):
    from tests.infra.test_wake_claims import claim_store

    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    await envelope.record_started(AUTHORITY, None)
    if reply == "failed_send":
        await send(store, verdict="failed")
    else:
        await envelope.record_silence(AUTHORITY, reason="held")

    def cancel_commit(_conn):
        raise asyncio.CancelledError

    engine = scenario.engine.sync_engine
    sa.event.listen(engine, "commit", cancel_commit)
    try:
        with act_pass(AUTHORITY, envelope):
            await settle_pass()
    finally:
        sa.event.remove(engine, "commit", cancel_commit)
    assert not await stimuli(scenario)
    await claim_store(scenario).recover(AT, timedelta(minutes=1), unit=UNIT)
    rows = await stimuli(scenario)
    assert len(rows) == 1
    [row] = rows
    assert (row.occurrence, row.cues) == (CONTEXT.pass_id, [])
    async with scenario.engine.connect() as conn:
        items = await store.read_pass_items(conn, UNIT, CONTEXT.pass_id)
        deed_id = await conn.scalar(sa.select(GRAPH_DEED.c.graph_id).where(
            GRAPH_DEED.c.unit == UNIT, GRAPH_DEED.c.pass_id == CONTEXT.pass_id,
        ))
        assert row.graph_id == deed_id
        assert list(row.dependents) == [item.id for item in items if item.kind != "started"]
        assert not await conn.scalar(sa.select(PENDING_PASS_STIMULUS.c.pass_id))


async def _held_called_pass(scenario, during):
    """Process A runs a called pass under its room's hold, `during` before its last item."""
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    delivery = DeliveryActs(
        envelope, RegistrationScope(scenario.policy, scenario.persons), services.revisions,
    )
    slots = ConversationSlots(maxlen=1, spawn=asyncio.ensure_future, policy=scenario.policy,
                              holds=SqlRoomHolds(scenario.engine))
    ctx = SimpleNamespace(message=MESSAGE, tag_id=CONTEXT.pass_id, tagger=None, documents=None,
                          subagents=None, computer=None, asked_about=None)

    async def called_pass():
        with delivery.pass_scope(ctx, "called", "", ""):
            await envelope.record_started(AUTHORITY, None)
            await envelope.record_tool(AUTHORITY, 0, tool_use("graph_read"), "ok", {})
            await send(store)
            await during()
            await envelope.record_tool(AUTHORITY, 1, tool_use("message_send"), "ok", {})

    hold = await slots.try_acquire(("signal", ROOM))
    assert hold is not None
    try:
        await hold.run(called_pass())
    finally:
        await slots.release_and_dispatch(("signal", ROOM))


@pytest.fixture
async def process_b(scenario, clean_pg_url):
    """Another process's claim store, over its own engine."""
    from tests.infra.test_wake_claims import claim_store

    engine = create_sql_engine(clean_pg_url)
    try:
        yield claim_store(replace(scenario, engine=engine))
    finally:
        await engine.dispose()


async def test_another_process_leaves_a_called_pass_until_its_room_is_free(scenario, process_b):
    async def recover_in_b():
        for _ in range(2):  # what its wake poll runs, twice
            await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)
        assert not await stimuli(scenario)

    await _held_called_pass(scenario, recover_in_b)  # settlement never ran: the row publishes
    await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)
    await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)
    [row] = await stimuli(scenario)
    assert row.occurrence == CONTEXT.pass_id and len(row.dependents) == 4


async def test_a_dead_holders_called_pass_is_published_once_its_hold_expires(
    scenario, process_b, clean_pg_url,
):
    async def die():
        raise RuntimeError("process A is gone")

    with pytest.raises(RuntimeError):
        await _held_called_pass(scenario, die)
    # A clean release ran on the way out; a dead process leaves its row until it expires.
    await SqlRoomHolds(scenario.engine).take(CONTEXT.room, "dead-process")
    await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)
    assert not await stimuli(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE room_hold SET held_until = now() - interval '1 s'"))
    await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)
    [row] = await stimuli(scenario)
    assert row.occurrence == CONTEXT.pass_id and len(row.dependents) == 3


async def test_a_hold_that_cannot_be_read_leaves_the_pending_pass(scenario, process_b):
    from tests.infra.test_situation_staleness import refuse_count

    async def recover_unreadable():
        with refuse_count(process_b._engine, "room_hold"), pytest.raises(sa.exc.DBAPIError):
            await process_b.recover(AT, timedelta(minutes=1), unit=UNIT)

    await _held_called_pass(scenario, recover_unreadable)
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(PENDING_PASS_STIMULUS.c.pass_id)) == CONTEXT.pass_id
    assert not await stimuli(scenario)


async def test_a_failed_append_is_recovered_from_the_recorded_pass(scenario):
    from tests.infra.test_situation_staleness import refuse_count
    from tests.infra.test_wake_claims import claim_store

    store = await _pass(scenario, extra=True)
    await ActEnvelope(store).record_started(AUTHORITY, None)
    with refuse_count(scenario.engine, "INSERT INTO graph_stimulus "):
        await store.settle_pass(AUTHORITY)
    assert not await stimuli(scenario)
    await claim_store(scenario).recover(AT, timedelta(minutes=1), unit=UNIT)
    rows = await stimuli(scenario)
    assert len(rows) == 1
    [row] = rows
    assert row.occurrence == CONTEXT.pass_id and len(row.dependents) == 4


async def test_the_claiming_wake_reads_the_pass_with_open_intentions(scenario):
    from nora.memory import WakeClosed
    from tests.infra.test_situation_staleness import intention
    from tests.infra.test_wake_claims import GROUP, POLICY, claim_store
    from tests.infra.test_wake_runner import WakeModel, runner

    await intention(scenario, "still-open")
    store = await _pass(scenario, extra=True)
    await store.settle_pass(AUTHORITY)
    claim = await claim_store(scenario).claim(GROUP, AT + timedelta(minutes=3), POLICY)
    assert claim and any(s.kind == "leftovers" for s in claim.stimuli)
    model = WakeModel([])
    assert await runner(scenario, model).run(claim) == WakeClosed()
    prompt = model.prompt()
    assert "Generated finding" in prompt and "Saved send" in prompt
    assert "message_send" in prompt and "still-open" in prompt and "hidden-token" not in prompt


async def test_the_called_pipeline_carries_unresolved_work_without_an_urgent_wake(scenario):
    from nora.memory import record_pass_failure
    from nora.testing import FakeRecordStore
    from tests.unit.test_engagement_pipeline import (
        ScriptedRunner,
        _build_pipeline,
        _drain,
        _reply_turns,
        _request,
    )

    class Vetoed(ScriptedRunner):
        async def invoke(self, **kwargs):
            await record_pass_failure(timed_out=False, veto=True)
            return await super().invoke(**kwargs)

    services, store = wiring(scenario)
    record_store = FakeRecordStore()
    record_store.delivery_acts = DeliveryActs(
        ActEnvelope(store), RegistrationScope(scenario.policy, scenario.persons),
        services.revisions,
    )
    runner = Vetoed(_reply_turns("Generated answer"))
    pipeline, _, _, background = _build_pipeline(runner=runner, record_store=record_store)
    await pipeline.run(_request(replace(_msg(), admitted_unit=UNIT), CONTEXT.pass_id))
    await _drain(background)
    assert len(runner.calls) == 1
    rows = await stimuli(scenario)
    assert [(row.occurrence, row.cues) for row in rows] == [(CONTEXT.pass_id, [])]
