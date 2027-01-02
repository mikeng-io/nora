"""`poll_create` and `poll_vote` over the real `Deliverer` and tools: her poll's words meet a
reply's guards, an unsupported platform or an oversized poll is refused before the bridge, and
only a confirmed act reads as done."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from nora.agent.guards import Deliverer
from nora.agent.lineage import LineagePolicy
from nora.agent.links import LinkCarry
from nora.agent.room import Room as AgentRoom
from nora.agent.surface import ToolScope
from nora.agent.tool_deps import (
    ConversationDeps,
    MemoryDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.doctrine.loader import DoctrineStore
from nora.domain.models import ConversationTarget, DeliveryStatus, PersonRef
from nora.domain.observation_render import object_handle
from nora.domain.observations import Observation, PollPayload, SourceScope
from nora.domain.ports import SendResult
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing import FakeRecordStore
from nora.testing.observations import FakeObservationStore
from tests.builders import HONG_KONG
from tests.test_doctrine_loader import write

PERSONS = Persons(by_person={"ada": PersonRef(person_id="ada", name="Ada")},
                  index={("signal", "+85200000001"): "ada"})
PHONE = "+852 9123 4567"


class _Bridge:
    """A bridge adapter that records poll and vote calls and answers as told."""

    def __init__(self, result: SendResult | None = None) -> None:
        self.result = result or SendResult(ok=True, timestamp=1700000000123,
                                           platform_message_id="1700000000123")
        self.polls: list[dict[str, Any]] = []
        self.votes: list[dict[str, Any]] = []

    async def poll(self, **kw: Any) -> SendResult:
        self.polls.append(kw)
        return self.result

    async def vote(self, **kw: Any) -> SendResult:
        self.votes.append(kw)
        return self.result


@pytest.fixture
def doctrine(tmp_path):
    d = tmp_path / "doctrine"
    d.mkdir()
    write(d, "constraints.md", name="guardrails", order=40, body="# Guardrails\n\nBe kind.")
    return DoctrineStore(d, canary="CANARY-1", display_name="Nora", metrics=Metrics()).get()


def _deliverer(doctrine, bridge, *, platform="signal", store=None, permitted=True,
               **kw: Any) -> Deliverer:
    return Deliverer(store=store or FakeRecordStore(), adapter=bridge,
                     target=ConversationTarget(platform, "room-a", "group"), doctrine=doctrine,
                     canary="CANARY-1", tag_id="tag-1", nora_sender_id="+85200000000",
                     message_cap=6, audience="tag", metrics=Metrics(),
                     send_permitted=permitted, **kw)


def _tools(deliverer, *, platform="signal", observations=None, kind="group") -> dict[str, Any]:
    tools = build_tools(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=FakeRecordStore(),
                conversation_id="room-a",
                conversation_type=kind,
                persons=PERSONS,
                deliverer=deliverer,
                metrics=Metrics(),
                room=AgentRoom(
                    platform=platform, conversation_id="room-a", roster_source=None, persons=PERSONS
                ),
            ),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(lineage=LineagePolicy(rooms=(), mode="off")),
                conversation=ConversationDeps(
                    observations=observations
                    if observations is not None
                    else FakeObservationStore()
                ),
            ),
        ),
    )
    return {t.tool_name: t for t in tools}


async def _call(tools: dict[str, Any], name: str, **args: Any) -> dict:
    events = [e async for e in tools[name].stream(
        {"toolUseId": "t", "name": name, "input": args}, {"agent": None})]
    return json.loads(events[-1].tool_result["content"][0]["text"])


async def test_a_sentence_a_reply_guard_blocks_is_blocked_as_a_poll_option(doctrine):
    bridge = _Bridge()
    reply = _deliverer(doctrine, bridge)
    assert await reply.deliver(f"Call {PHONE}") is False
    blocked = reply.last_outcome

    poll = _deliverer(doctrine, bridge)
    outcome = await poll.poll(question="Who drives?", options=("Ada", f"Call {PHONE}"),
                              multiple=False)

    assert outcome == blocked == "egress_block"
    assert bridge.polls == []


async def test_a_number_split_between_the_question_and_an_option_is_blocked(doctrine):
    bridge = _Bridge()
    outcome = await _deliverer(doctrine, bridge).poll(
        question=f"Call {PHONE[:4]}", options=(PHONE[5:], "Nobody"), multiple=False)

    assert outcome == "egress_block"
    assert bridge.polls == []


@pytest.mark.parametrize(("question", "options"), [
    ("Call +852 91**23 45**67?", ("Yes", "No")),
    ("Who drives?", ("Ada", "Call +852 91**23 45**67")),
])
async def test_a_number_split_by_markdown_is_blocked_in_a_poll(doctrine, question, options):
    bridge = _Bridge()
    outcome = await _deliverer(doctrine, bridge).poll(
        question=question, options=options, multiple=False)

    assert outcome == "egress_block"
    assert bridge.polls == []


async def test_a_document_link_no_tool_gave_her_is_removed_from_a_poll(doctrine):
    bridge, links = _Bridge(), LinkCarry()
    links.claim_documents("https://nora.example")
    d = _deliverer(doctrine, bridge, links=links)
    await d.poll(question="Read https://nora.example/documents/abc123def456 first?",
                 options=("Yes", "No"), multiple=False)

    assert "documents/" not in bridge.polls[0]["question"]


async def test_a_poll_a_scheduled_turn_posts_records_its_intent_and_its_words(doctrine):
    store = FakeRecordStore()
    d = _deliverer(doctrine, _Bridge(), store=store, intent="ask about Saturday")
    await d.poll(question="Saturday hike?", options=("Sai Kung", "Lantau"), multiple=False)

    assert json.loads(store.rows[0]["raw_json"])["intent"] == "ask about Saturday"
    assert d.sent_texts == ("[poll] Saturday hike? (Sai Kung / Lantau)",)


async def test_a_confirmed_poll_is_audited_sent_and_answers_the_turn(doctrine):
    store, bridge = FakeRecordStore(), _Bridge()
    d = _deliverer(doctrine, bridge, store=store)
    out = await _call(_tools(d), "poll_create", question="Saturday hike?",
                      options=["Sai Kung", "Lantau"])

    assert out["status"] == "ok"
    assert bridge.polls == [{"target": d._target, "question": "Saturday hike?",
                             "options": ("Sai Kung", "Lantau"), "multiple": False}]
    [row] = store.rows
    assert row["delivery_status"] == DeliveryStatus.SENT
    assert row["platform_message_id"] == "1700000000123"
    assert d.delivered is True


async def test_an_uncertain_poll_is_never_reported_posted_or_retried(doctrine):
    store, bridge = FakeRecordStore(), _Bridge(SendResult(ok=False, uncertain=True))
    d = _deliverer(doctrine, bridge, store=store)
    out = await _call(_tools(d), "poll_create", question="Saturday hike?",
                      options=["Sai Kung", "Lantau"])

    assert out["status"] == "unavailable"
    assert "Do not retry" in out["note"]
    assert len(bridge.polls) == 1
    assert store.rows[0]["delivery_status"] == DeliveryStatus.UNCERTAIN
    assert d.delivered is False


async def test_one_poll_goes_out_a_turn_even_when_two_are_asked_at_once(doctrine):
    bridge = _Bridge()
    d = _deliverer(doctrine, bridge)
    polls = [d.poll(question=q, options=("Yes", "No"), multiple=False) for q in ("Hike?", "Swim?")]
    assert sorted(await asyncio.gather(*polls)) == ["poll_spent", "sent"]
    assert len(bridge.polls) == 1


async def test_a_poll_a_guard_blocked_may_be_corrected(doctrine):
    bridge = _Bridge()
    d = _deliverer(doctrine, bridge)
    await d.poll(question=f"Call {PHONE}?", options=("Yes", "No"), multiple=False)
    assert await d.poll(question="Hike?", options=("Yes", "No"), multiple=False) == "sent"


async def test_an_adapter_without_polls_is_unsupported_and_writes_no_row(doctrine):
    store = FakeRecordStore()
    d = _deliverer(doctrine, object(), store=store)
    assert await d.poll(question="Hike?", options=("Yes", "No"), multiple=False) == "unsupported"
    assert await d.vote(poll="poll:a", options=("1",)) == "unsupported"
    assert store.rows == []


async def test_a_poll_cancelled_on_the_wire_leaves_the_turn_unresolved(doctrine):
    started = asyncio.Event()

    class _Hanging(_Bridge):
        async def poll(self, **kw: Any) -> SendResult:
            started.set()
            return await asyncio.Future()

    d = _deliverer(doctrine, _Hanging())
    task = asyncio.create_task(d.poll(question="Hike?", options=("Yes", "No"), multiple=False))
    await started.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert d.send_unresolved == 1

    settled = _deliverer(doctrine, _Bridge())
    await settled.poll(question="Hike?", options=("Yes", "No"), multiple=False)
    assert settled.send_unresolved == 0


async def test_an_uncertain_vote_is_not_sent_again_on_that_poll(doctrine):
    bridge = _Bridge(SendResult(ok=False, uncertain=True))
    d = _deliverer(doctrine, bridge)
    assert [await d.vote(poll="poll:a", options=("1",)) for _ in range(2)] == ["send_uncertain"] * 2
    assert len(bridge.votes) == 1


def test_only_a_called_pass_holds_the_vote():
    assert ToolScope(platform="signal").admits("poll_vote")
    assert not ToolScope(platform="signal", tag_turn=False).admits("poll_vote")
    assert ToolScope(platform="signal", tag_turn=False).admits("poll_create")


@pytest.mark.parametrize(("platform", "status"), [
    ("signal", "unavailable"), ("discord", "unavailable"), ("whatsapp", "ok")])
async def test_a_direct_chat_takes_a_poll_only_where_the_platform_does(doctrine, platform, status):
    store, bridge = FakeRecordStore(), _Bridge()
    d = _deliverer(doctrine, bridge, platform=platform, store=store)
    out = await _call(_tools(d, platform=platform, kind="dm"), "poll_create",
                      question="Hike?", options=["Yes", "No"])
    assert out["status"] == status
    assert len(bridge.polls) == len(store.rows) == (status == "ok")


async def test_a_held_poll_never_reaches_the_bridge(doctrine):
    bridge = _Bridge()
    out = await _call(_tools(_deliverer(doctrine, bridge, permitted=False)), "poll_create",
                      question="Saturday hike?", options=["Sai Kung", "Lantau"])
    assert out["status"] == "held_for_review"
    assert bridge.polls == []


@pytest.mark.parametrize(("platform", "tool", "args"), [
    ("instagram", "poll_create", {"question": "Hike?", "options": ["Yes", "No"]}),
    ("discord", "poll_vote", {"object": "poll:abc", "options": ["Yes"]}),
    ("whatsapp", "poll_vote", {"object": "poll:abc", "options": ["Yes"]}),
    ("instagram", "poll_vote", {"object": "poll:abc", "options": ["Yes"]}),
    ("telegram", "poll_create", {"question": "Hike?", "options": ["Yes", "No"]}),
    ("telegram", "poll_vote", {"object": "poll:abc", "options": ["Yes"]}),
])
async def test_an_unsupported_platform_refuses_before_any_effect(doctrine, platform, tool, args):
    bridge = _Bridge()
    d = _deliverer(doctrine, bridge, platform=platform)
    out = await _call(_tools(d, platform=platform), tool, **args)

    assert out["status"] == "unavailable"
    assert "cannot" in out["note"] or "does not let you vote" in out["note"]
    assert bridge.polls == bridge.votes == []


@pytest.mark.parametrize(("platform", "options", "question", "say"), [
    ("signal", [f"o{i}" for i in range(11)], "Pick", "between 2 and 10 options"),
    ("whatsapp", [f"o{i}" for i in range(13)], "Pick", "between 2 and 12 options"),
    ("discord", ["x" * 56, "b"], "Pick", "at most 55 characters"),
    ("discord", ["a", "b"], "q" * 301, "question to at most 300"),
    ("signal", ["Same", "same"], "Pick", "every option different"),
])
async def test_a_poll_outside_the_platform_limits_says_what_to_change(
        doctrine, platform, options, question, say):
    bridge = _Bridge()
    out = await _call(_tools(_deliverer(doctrine, bridge, platform=platform),
                             platform=platform), "poll_create", question=question, options=options)
    assert out["status"] == "refused"
    assert say in out["note"]
    assert bridge.polls == []


async def _recorded_poll(*, multi: bool = False, state: str = "open",
                         options=(("0", "Ramen"), ("1", "Sushi"))) -> tuple[Any, str]:
    store = FakeObservationStore()
    scope = SourceScope(platform="signal", account_key="acct", conversation_id="room-a")
    await store.append(observation=Observation(
        object_kind="poll", scope=scope, object_ref="poll:+85200000001:1700000000000",
        operation="create", actor_id="+85200000001", actor_status="known",
        payload=PollPayload(question="Dinner?", options=options,
                            multi_select=multi, state=state)),
        event_id="e-1", source_digest="d-1")
    return store, object_handle("poll", "poll:+85200000001:1700000000000", account_key="acct")


async def test_a_vote_names_the_bridges_own_poll_and_option_refs(doctrine):
    store, handle = await _recorded_poll()
    bridge = _Bridge()
    out = await _call(_tools(_deliverer(doctrine, bridge), observations=store), "poll_vote",
                      object=handle, options=[" sushi "])
    assert out["status"] == "ok"
    assert [(v["poll"], v["options"]) for v in bridge.votes] == [
        ("poll:+85200000001:1700000000000", ("1",))]


@pytest.mark.parametrize(("state", "options", "say"), [
    ("closed", ["Sushi"], "closed"),
    ("open", ["Pizza"], "Use poll_read to see the options"),
    ("open", ["Ramen", "Sushi"], "one choice"),
])
async def test_a_vote_that_cannot_be_cast_says_why_and_sends_nothing(
        doctrine, state, options, say):
    store, handle = await _recorded_poll(state=state)
    bridge = _Bridge()
    out = await _call(_tools(_deliverer(doctrine, bridge), observations=store), "poll_vote",
                      object=handle, options=options)
    assert out["status"] == "refused"
    assert say in out["note"]
    assert "Ramen" not in out["note"]
    assert bridge.votes == []


async def test_a_label_two_options_share_is_refused_rather_than_guessed(doctrine):
    store, handle = await _recorded_poll(
        options=(("0", "Yes"), ("1", "yes"), ("2", None), ("3", "Sai  Kung")))
    bridge = _Bridge()
    tools = _tools(_deliverer(doctrine, bridge), observations=store)
    for label, say in (("Yes", "Two options"), ("", "No option")):
        out = await _call(tools, "poll_vote", object=handle, options=[label])
        assert say in out["note"]
    assert bridge.votes == []
    await _call(tools, "poll_vote", object=handle, options=["sai kung"])
    assert [v["options"] for v in bridge.votes] == [("3",)]
