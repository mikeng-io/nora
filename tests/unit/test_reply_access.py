"""Every act of a turn asks again whether the person it answers may still be answered."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.guards import Deliverer
from nora.agent.registry import ToolRegistry
from nora.agent.reply_access import ASK_AGAIN_AFTER, ReplyAccess
from nora.app.fire import FAILED_ERROR, SENT
from nora.config_reload import LivePersons, LivePolicy
from nora.doctrine.loader import Doctrine
from nora.domain.managed import (
    AUTHORITY_BLOCKED,
    CheckResult,
    allowed,
    check_denied,
    check_unavailable,
)
from nora.domain.models import ConversationTarget, PersonRef
from nora.domain.ports import EngageDecision, OutboundAttachment, OutboundQuote, SendResult
from nora.engagement.run_again import may_last
from nora.engagement.stages import indicate
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner, FakeRecordStore, ScriptedTurn
from tests.fakes import SinkSender
from tests.unit.test_engagement_pipeline import (
    MILES,
    ScriptedRunner,
    _build_pipeline,
    _drain,
    _FakeAdapter,
    _request,
)
from tests.unit.test_fire_path import _fire_path, _FireAdapter, _job_occasion
from tests.unit.test_reaction_send import ROW

DOCTRINE = Doctrine(sections=(), text="", doctrine_text="", sha256="test", runtime_context="",
                    loaded_at=0.0)
QUOTE = OutboundQuote(ts=1000, author_id="sender", platform_message_id="m1")
PICTURE = OutboundAttachment(content=b"generated", media_type="image/png", filename="p.png")


class _Platform(SinkSender):
    """Takes every kind of act, and says which left."""

    def __init__(self) -> None:
        super().__init__()
        self.left: list[str] = []

    async def send(self, target: Any, text: str, **kw: Any) -> SendResult:
        self.left.append("media" if kw.get("attachments") else "text")
        return SendResult(ok=True)

    async def react(self, **kw: Any) -> SendResult:
        self.left.append("reaction")
        return SendResult(ok=True)

    async def poll(self, **kw: Any) -> SendResult:
        self.left.append("poll")
        return SendResult(ok=True)

    async def vote(self, **kw: Any) -> SendResult:
        self.left.append("vote")
        return SendResult(ok=True)


class _Access:
    """Answers each question with the next of `answers`, the last one from then on."""

    def __init__(self, *answers: CheckResult | Exception) -> None:
        self.answers = list(answers)
        self.asked = 0

    async def resolve_ref(self, platform: str, sender_id: str) -> PersonRef:
        return MILES

    async def permitted(self, **_: Any) -> CheckResult:
        self.asked += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def _no_time(_: float) -> None:
    """Stands for the wait between two questions."""


#: The questions of one send that gets no answer: the first, and one after each wait.
UNANSWERED = 1 + len(ASK_AGAIN_AFTER)


def _turn(*answers: CheckResult | Exception) -> tuple[Deliverer, _Platform, _Access, ReplyAccess]:
    access, platform, metrics = _Access(*answers), _Platform(), Metrics()
    permit = ReplyAccess(access, platform="signal", conversation_id="room", sender_id="sender",
                         metrics=metrics, pause=_no_time)
    deliverer = Deliverer(
        store=FakeRecordStore(), adapter=platform,
        target=ConversationTarget("signal", "room", "group"), doctrine=DOCTRINE, canary="CANARY",
        tag_id="tag", nora_sender_id="nora", message_cap=6, audience="tag", metrics=metrics,
        send_permitted=permit.allowed)
    return deliverer, platform, access, permit


ACTS = {
    "text": lambda d: d.deliver("hello"),
    "media": lambda d: d.deliver("look", attachments=(PICTURE,)),
    "reaction": lambda d: d.react(emoji="👍", row=ROW, quote=QUOTE),
    "poll": lambda d: d.poll(question="Where?", options=("here", "there"), multiple=False),
    "vote": lambda d: d.vote(poll="p1", options=("1",)),
}


@pytest.mark.parametrize("act", ACTS)
async def test_every_kind_of_act_leaves_after_one_question_and_only_on_a_yes(act):
    deliverer, platform, access, _ = _turn(allowed())
    await ACTS[act](deliverer)
    assert (platform.left, access.asked) == ([act], 1)

    for answer, asked in ((check_denied(), 1), (check_unavailable(), UNANSWERED),
                          (RuntimeError("generated outage"), UNANSWERED)):
        deliverer, platform, access, _ = _turn(answer)
        await ACTS[act](deliverer)
        assert (platform.left, access.asked) == ([], asked)


async def test_a_refusal_stands_for_the_rest_of_the_turn():
    deliverer, platform, access, permit = _turn(check_denied(), allowed())
    for act in ACTS.values():
        await act(deliverer)
    assert (platform.left, access.asked) == ([], 1)
    assert permit.refused and not permit.unanswered


async def test_an_answer_that_comes_after_a_moment_lets_the_send_go():
    deliverer, platform, access, permit = _turn(check_unavailable(), check_unavailable(), allowed())
    assert await deliverer.deliver("hello")
    assert (platform.left, access.asked) == (["text"], 3)
    assert not permit.refused


async def test_an_outage_that_outlasts_the_wait_stops_the_rest_of_the_turn():
    deliverer, platform, access, permit = _turn(*[check_unavailable()] * UNANSWERED, allowed())
    assert not await deliverer.deliver("first")
    assert deliverer.last_outcome == "access_unavailable"
    assert not await deliverer.deliver("in other words")
    assert (platform.left, access.asked) == ([], UNANSWERED)
    assert permit.unanswered


@pytest.mark.parametrize("tool", sorted(NATIVE_TOOLS))
def test_a_tool_that_may_change_something_keeps_the_turn_from_running_again(tool):
    asks_first = tool in ("message_send", "poll_create", "poll_vote")
    changes = NATIVE_TOOLS[tool].side_effect_state != "none"
    assert may_last(tool, {}) == (changes and not asks_first)
    if not NATIVE_TOOLS[tool].read_only and tool != "skills":
        assert changes  # a tool that writes and says it changes nothing would be repeated


def test_words_for_another_room_and_an_outside_servers_tool_count_as_lasting():
    assert may_last("message_send", {"text": "hello", "room": "room:other"})
    assert not may_last("message_send", {"text": "hello"})
    assert may_last("demo_server_status", {})


async def test_a_person_blocked_until_a_change_is_confirmed_is_refused_not_waited_for():
    deliverer, platform, _, permit = _turn(check_unavailable(AUTHORITY_BLOCKED))
    assert not await deliverer.deliver("hello")
    assert platform.left == []
    assert permit.refused and not permit.unanswered


@pytest.mark.parametrize(("answer", "status"), [
    (check_denied(), "refused"), (check_unavailable(), "unavailable")])
async def test_she_is_told_why_nothing_went_and_never_to_reword_it(answer, status):
    deliverer, *_ = _turn(answer)
    specs = ToolRegistry().specs(
        store=FakeRecordStore(), conversation_id="room", conversation_type="group", persons=None,
        deliverer=deliverer, metrics=Metrics(), room=SimpleNamespace(
            platform="signal", conversation_id="room", tagger=None), transcript=())
    tools = {spec.name: spec for spec in specs}
    said = await tools["message_send"].call(text="hello")
    asked = await tools["poll_create"].call(question="Where?", options=["here", "there"])
    assert said["status"] == asked["status"] == status
    assert said["note"] == asked["note"]
    assert "End the turn." in said["note"]


def _files() -> tuple[LivePersons, LivePolicy]:
    room = Conversation("signal", frozenset({"g1"}), frozenset({"miles"}), primary_id="g1")
    return (LivePersons(Persons({"miles": MILES}, {("signal", "+852111"): "miles"})),
            LivePolicy(Policy((room,), _by_id={("signal", "g1"): room})))


def _without_miles(policy: Policy) -> Policy:
    room = dataclasses.replace(policy.conversations[0], persons=frozenset({"other"}))
    return Policy((room,), _by_id={("signal", "g1"): room})


class _ReloadsFirst(ScriptedRunner):
    """The operator's edited policy goes live while the model works."""

    def __init__(self, policy: LivePolicy | None) -> None:
        super().__init__([ScriptedTurn(
            tool_calls=[("message_send", {"text": "an answer"})], final_text="an answer")])
        self.policy = policy

    async def invoke(self, **kwargs: Any) -> Any:
        if self.policy is not None:
            self.policy.swap(_without_miles(self.policy.current))
        return await super().invoke(**kwargs)


@pytest.mark.parametrize("reloads", [False, True])
async def test_an_edited_policy_file_stops_the_reply_of_the_turn_under_way(reloads):
    persons, policy = _files()
    adapter = _FakeAdapter()
    pipeline, metrics, _, background = _build_pipeline(
        adapter=adapter, policy=policy, runner=_ReloadsFirst(policy if reloads else None))
    pipeline._access = IdentityAccess.for_files(persons, policy)
    await pipeline.run(_request())
    await _drain(background)
    assert adapter.texts == ([] if reloads else ["an answer"])
    assert metrics.get("nora_denied_senders_total") == int(reloads)


@pytest.mark.parametrize(("answer", "outcome", "said"), [
    (allowed(), SENT, ["it is done"]),
    (check_denied(), FAILED_ERROR, []),
    (check_unavailable(), FAILED_ERROR, []),
])
async def test_a_turn_that_brings_a_finished_job_asks_about_who_started_it(
        doctrine_store, answer, outcome, said):
    persons = Persons({"miles": MILES}, {})
    adapter = _FireAdapter()
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=Metrics(), adapter=adapter,
        runner=FakeAgentRunner([ScriptedTurn(
            tool_calls=[("message_send", {"text": "it is done"})], final_text="it is done")]))
    access = _Access(answer)
    path._access.permitted, path._pause = access.permitted, _no_time
    assert await path.speak(_job_occasion()) == outcome
    assert adapter.texts == said
    assert access.asked == (UNANSWERED if answer.must_wait else 1)


class _Reacts(_FakeAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.marks: list[tuple[str, bool]] = []

    async def react(self, *, emoji: str, remove: bool = False, **_: Any) -> SendResult:
        self.marks.append((emoji, remove))
        return SendResult(ok=True)


@pytest.mark.parametrize("answer", [check_denied(), check_unavailable()])
async def test_a_refused_turn_takes_its_progress_mark_back_and_leaves_no_other(answer):
    adapter = _Reacts()
    pipeline, *_, background = _build_pipeline(adapter=adapter, runner=_ReloadsFirst(None))
    pipeline._access.permitted, pipeline._pause = _Access(answer).permitted, _no_time
    await pipeline.run(_request())
    await _drain(background)
    assert adapter.texts == []
    assert adapter.marks == [(indicate.ACK, False), (indicate.ACK, True)]


class _Commands:
    """A room command whose own check passed: its sender administers the room."""

    def parse(self, message: Any) -> str:
        return "the member is registered"


async def test_a_room_command_is_answered_to_an_administrator_who_may_not_speak():
    adapter = _FakeAdapter()
    pipeline, *_, background = _build_pipeline(adapter=adapter, room_commands=_Commands())
    pipeline._access.permitted = _Access(check_denied()).permitted
    await pipeline.run(dataclasses.replace(
        _request(), occasion="room_command",
        decision=EngageDecision(engage=False, reason="room_command")))
    await _drain(background)
    assert adapter.texts == ["the member is registered"]
