"""A member's post, story or account, the reflection that intends a like, a comment or a follow,
and the pass of her own that does it.

The models are scripted, but each takes its handles from the prompt it was really shown."""

import json
import re
from collections.abc import AsyncIterable, Callable, Collection
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from strands.models.model import Model

from nora.agent.dreamer import RegistryToolSource
from nora.agent.factory import build_retry_policy
from nora.agent.registry import ToolRegistry
from nora.app.agent_runner import LiveAgentRunner
from nora.app.own_comment import OwnComments
from nora.app.public_turn import PublicTurn
from nora.doctrine.loader import DoctrineStore
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.social_actions import ActionFailureKind, ActionOutcome, WriteCap
from nora.domain.social_stream import SocialItem
from nora.domain.ticks import tick_of_at
from nora.infra.social import PersonsSubjectIndex
from nora.infra.social.summons_client import InstagramSummonsClient
from nora.infra.sql.cognitive_graph_schema import INTENTION, NORA_PASS_OUTPUT
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory import ACTED_INSTEAD, ActEnvelope, WakeClaim, WakeClosed
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.recorded_social_items import SqlRecordedSocialItems
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.social.app.actions import SocialActionExecutor
from nora.testing import FakeAgentRunner, FakeRosterSource, FakeSocialActionAdapter
from nora.testing.scripted_agent import ScriptedTurn
from tests.fakes import FixedModelSource
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_pass_leftovers import opening, wiring
from tests.infra.test_proactive_pass import setup
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import refuse_count
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_runner import WakeModel, runner
from tests.unit.summons_bridge import FakeSummonsBridge, serve

Call = tuple[str, dict[str, Any]]

_CAPTION = "First pot from the new kiln!"
_CONTENT = "Like the post about the first pot, with no message, because they waited weeks for it."
#: Known to the unit alone: in the intention, in a claim and in the room.
_UNIT_ONLY = "their studio in the harbour flat closes in March"
_WORDS = "That glaze came out of the kiln like rain."
_STRAY = ("message_send", {"text": "(no need to send)"})
_STORY_ENDS = AT + timedelta(hours=24)


class _Wake(WakeModel):
    """Commits what `decide` makes of the prompt."""

    def __init__(self, decide: Callable[[str], dict[str, Any]]) -> None:
        super().__init__([ScriptedTurn(tool_calls=[("graph_commit", {})])])
        self.decide = decide

    async def stream(self, *args: Any, **kwargs: Any):
        if self.turn == 0:
            prompt = (kwargs.get("messages") or args[0])[0]["content"][0]["text"]
            self._inputs[0] = json.dumps({"operations": [self.decide(prompt)]})
        async for event in super().stream(*args, **kwargs):
            yield event


class _Speaker(Model):
    """The real loop over a model that acts on the post by the handle its prompt gives, on `target`
    or on the person in `arguments`, then makes each call of `after`; or makes those first,
    `at_once` in the act's own step."""

    model_id = "fixture-model"

    def __init__(
        self, *after: Call, tool: str = "social_engage", arguments: dict[str, str] | None = None,
        target: dict[str, str] | None = None, at_once: bool = False,
        before_words: Callable[[], None] = lambda: None,
    ) -> None:
        self.tool, self.arguments = tool, arguments or {"action": "like"}
        self.after, self.target, self.at_once = after, target, at_once
        self.before_words = before_words
        self.prompt, self.results = "", []

    def update_config(self, **model_config: Any) -> None: ...

    def get_config(self) -> Any:
        return {}

    async def structured_output(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def invoke(self, **call: Any):
        self.prompt = call["tag_message"]
        target = self.target or ({} if "person" in self.arguments else {
            "item_handle": _handle(self.prompt, _CAPTION)})
        act: Call = (self.tool, {**self.arguments, **target})
        self.steps = [[*self.after, act]] if self.at_once else [[act], *([c] for c in self.after)]
        self.taken = 0
        ended = await LiveAgentRunner(
            models=FixedModelSource(self), retry=build_retry_policy(timeout_seconds=30.0),
        ).invoke(**call)
        self.results = [json.loads(block["toolResult"]["content"][0]["text"])
                        for message in ended[2].messages for block in message["content"]
                        if "toolResult" in block]
        return ended

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        calls = self.steps[self.taken] if self.taken < len(self.steps) else []
        self.taken += 1
        if self.taken == 2:
            self.before_words()
        yield {"messageStart": {"role": "assistant"}}
        for index, (name, arguments) in enumerate(calls):
            yield {"contentBlockStart": {"start": {"toolUse": {
                "name": name, "toolUseId": f"t{self.taken}-{index}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
            yield {"contentBlockStop": {}}
        if not calls:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": "done"}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if calls else "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                            "metrics": {"latencyMs": 1}}}


def _handle(prompt: str, words: str) -> str:
    found = re.search(rf"^\[(\w+)\].*{re.escape(words)}", prompt, re.MULTILINE)
    assert found, prompt
    return found[1]


@dataclass
class _World:
    scenario: Scenario
    now: datetime = AT
    off: set[str] = field(default_factory=set)
    reflected: set[str] = field(default_factory=set)
    writer: OwnComments | None = None
    remembered: str = ""  # What the last pass of her own was shown.

    async def start(self, *, story: bool = False) -> None:
        scenario = self.scenario
        kind = "story_frame" if story else "post"
        bind_sql_clock(scenario.engine, lambda: self.now)
        rooms = tuple(replace(room, proactive=True) for room in scenario.policy.rooms())
        scenario.policy = Policy(rooms, _by_id={(r.platform, a): r for r in rooms for a in r.ids})
        scenario.persons = replace(
            scenario.persons, _instagram_igids={PERSON: frozenset({"1001"})},
            index={**scenario.persons.index, ("signal", "account-1"): PERSON})
        await pointers(scenario)
        registration = SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons),
            RuntimeRevisions({}, scenario.policy, scenario.persons), clock=lambda: self.now)
        await SqlSocialStreamStore(scenario.engine, registration=registration).insert_item(
            SocialItem(network="instagram", item_id="64", account="1001", kind=kind,
                       taken_at=AT, expires_at=_STORY_ENDS if story else None, caption=_CAPTION,
                       alt_text=None, media=()),
            person=PERSON, origin="poll", seen_at=AT)
        self.bridge = FakeSocialActionAdapter()
        self.executor = SocialActionExecutor(
            adapters={"instagram": self.bridge},
            subjects=PersonsSubjectIndex(scenario.persons, scenario.policy), accounts=None,
            envelope=ActEnvelope(wiring(scenario, clock=lambda: self.now)[1]),
            signing_secret=b"generated", enabled_tiers={"instagram": frozenset({1, 2, 3})},
            proactive={WriteCap.LIKE: 5, WriteCap.FOLLOW: 2, WriteCap.COMMENT: 1},
            public_writer=lambda: self.writer, not_followed=lambda: (PERSON,),
            permitted_rooms=frozenset({ROOM}),
            recorded_items=SqlRecordedSocialItems(
                scenario.engine, lambda: self.now, social_off=self._who_is_off),
            clock=lambda: self.now)

    async def _who_is_off(self, among: Collection[str]) -> frozenset[str]:
        return frozenset(among) & self.off

    async def reflect(self, name: str, decide: Callable[[str], dict[str, Any]]) -> str:
        """One wake over what waits; the prompt it was shown."""
        self.now += timedelta(minutes=10)
        model = _Wake(decide)
        source = RegistryToolSource(
            registry=ToolRegistry(social_actions=self.executor), store=None,
            persons=self.scenario.persons, metrics=Metrics(),
            rosters={"signal": FakeRosterSource(groups={ROOM: (frozenset({"account-1"}),)})})
        waiting = tuple(s for s in await SqlGraphStimuli(self.scenario.engine).read(UNIT)
                        if s.kind != "intention_due" and s.graph_id not in self.reflected)
        self.reflected |= {s.graph_id for s in waiting}
        assert await runner(self.scenario, model, lookup_source=source).run(
            WakeClaim(GROUP, waiting, self.now, name)) == WakeClosed()
        assert '"status": "ok"' in str(model.seen[-1][-1]), model.seen[-1][-1]
        return model.prompt()

    async def intend(self, *cited: str, content: str = _CONTENT) -> str:
        return await self.reflect("intends-an-act", lambda prompt: opening(
            content=content, owed_to=PERSON, delivery="choose_moment", rooms=[f"signal:{ROOM}"],
            trigger={"kind": "time", "at": (self.now + timedelta(minutes=5)).isoformat()},
            citations=[_handle(prompt, _CAPTION), *cited]))

    async def asked_for_later(self) -> None:
        """A member asks in the room, and the reflection cites their message beside the post."""
        await self.scenario.item("asked-later", "Like my new pot post tonight?", at=self.now)
        await SqlGraphStimuli(self.scenario.engine).append(GraphStimulus(
            UNIT, "new_item", "asked-later", self.now, "messages", room=f"signal:{ROOM}"))
        await self.intend("asked-later")

    async def come_due(
        self, *after: Call, content: str = _CONTENT, **how: Any,
    ) -> tuple[Any, list[str]]:
        """The pass that takes the intention up: the tools' answers, and what a room was sent."""
        self.now += timedelta(minutes=6)
        await SqlDueSchedules(self.scenario.engine).publish_due(tick_of_at(self.now))
        speaker = _Speaker(*after, **how)
        poller, sender, _ = setup(
            self.scenario, speaker, now=lambda: self.now, social_actions=self.executor,
            roster=FakeRosterSource(groups={ROOM: (frozenset({"account-1"}),)}))
        await poller.poll()
        await poller.poll()
        self.remembered = speaker.prompt
        assert content in speaker.prompt.split("<intention_due_now ", 1)[1]
        return speaker.results if after else speaker.results[0], sender.texts

    def done(self) -> list[tuple[WriteCap, str]]:
        return [(verb, target) for verb, target, *_ in self.bridge.calls]


@pytest.fixture
async def world(scenario: Scenario) -> _World:
    world = _World(scenario)
    await world.start()
    return world


async def test_a_members_post_leads_to_one_like_and_no_message(world: _World) -> None:
    first = await world.intend()
    offered = first.split("Proactive acts per room:", 1)[1]
    assert offered.count("social_engage") == 1  # only the room that is permitted

    answer, sent = await world.come_due()
    assert (answer["status"], sent) == ("ok", [])
    assert "without a message" in answer["note"]
    assert world.done() == [(WriteCap.LIKE, "post:BA")]

    # The next reflection meets the deed beside the intention, and settles it.
    second = await world.reflect("settles-the-like", lambda prompt: {
        "op": "drop", "base": _handle(prompt, _CONTENT)})
    assert "1 social action (done), 1 social engage (ok); ended silent" in second
    rows = (await _rows(world.scenario.engine, INTENTION)).values()
    assert {row["state"] for row in rows} == {"superseded", "ended"}


async def test_a_member_who_turned_social_reading_off_meanwhile_gets_no_like(
    world: _World,
) -> None:
    await world.intend()
    world.off.add(PERSON)
    answer, sent = await world.come_due()
    assert (answer["status"], sent, world.done()) == ("nothing_found", [], [])


@pytest.mark.parametrize("ended", [False, True], ids=["up", "ended"])
async def test_a_members_story_gets_its_like_only_while_it_is_up(
    scenario: Scenario, ended: bool,
) -> None:
    world = _World(scenario)
    await world.start(story=True)
    if ended:
        world.now = _STORY_ENDS - timedelta(minutes=15)  # Reflected on 5 minutes before the end.
    prompt = await world.intend()
    [shown] = [line for line in prompt.splitlines() if _CAPTION in line]
    assert "Social story frame" in shown and "Up until" in shown

    answer, sent = await world.come_due()
    assert sent == [] and answer["status"] == ("refused" if ended else "ok")
    assert world.done() == ([] if ended else [(WriteCap.LIKE, "story:64_1001")])


async def test_a_members_account_leads_to_one_follow(world: _World) -> None:
    content = "Follow Fixture reader on Instagram, because they post their pots there."
    first = await world.intend(content=content)
    assert "never tried to: Fixture reader\n" in first

    (answer, message), sent = await world.come_due(
        _STRAY, content=content, tool="social_relation",
        arguments={"action": "follow", "person": "Fixture reader"})
    assert (answer["status"], message["status"], sent) == ("ok", "refused", [])
    assert world.done() == [(WriteCap.FOLLOW, "account:1001")]
    second = await world.reflect("settles-the-follow", lambda prompt: {
        "op": "drop", "base": _handle(prompt, content)})
    assert "1 social action (done), 1 social relation (ok); ended silent" in second
    # Another follow is still open today, but nobody is left whom she has not tried.
    assert "social_relation" in second and "you do not follow on Instagram" not in second


async def test_a_members_post_leads_to_one_comment_that_knows_nothing_of_the_unit(
    world: _World,
) -> None:
    await world.scenario.claim("secret-claim", content={"text": f"Told in private: {_UNIT_ONLY}"})
    await world.scenario.item("secret-line", body=f"By the way, {_UNIT_ONLY}")
    shown: list[dict[str, Any]] = []
    writes = FakeAgentRunner(
        [ScriptedTurn(tool_calls=[("message_send", {"text": _WORDS})])], on_call=shown.append)
    content = f"Comment on the post about the first pot, because {_UNIT_ONLY}."
    async for url in serve(FakeSummonsBridge()):
        world.writer = _writer(world.scenario, url, writes)
        first = await world.intend(content=content)
        assert "social_publish" in first
        (answer, message), sent = await world.come_due(
            _STRAY, content=content, tool="social_publish", arguments={"action": "comment"})
    assert (answer["status"], answer["comment"]) == ("ok", _WORDS)
    assert (message["status"], sent) == ("refused", [])
    assert world.done() == [(WriteCap.COMMENT, "post:BA")]
    assert world.bridge.said == {"post:BA": _WORDS}

    assert world.remembered.count(_UNIT_ONLY) >= 2  # In the intention, and in what she remembers.
    [call] = shown
    reached = repr((call["doctrine"].text, call["pre_fill"], call["tag_message"], call["ctx"],
                    [tool.tool_spec for tool in call["tools"]]))
    assert "herons are huge" in reached  # The thread did reach the one who writes.
    for private in (
        _UNIT_ONLY, _CAPTION, "Comment on the post", PERSON, "Fixture reader", UNIT, ROOM,
    ):
        assert private not in reached

    second = await world.reflect("settles-the-comment", lambda prompt: {
        "op": "drop", "base": _handle(prompt, content)})
    assert f"posting “{_WORDS}” in public" in second
    assert "social_publish" not in second.split("Proactive acts per room:", 1)[1]


def _writer(scenario: Scenario, url: str, writes: FakeAgentRunner) -> OwnComments:
    metrics = Metrics()
    return OwnComments(
        client=InstagramSummonsClient(base_url=url, timeout_seconds=5), handle="noraexample",
        clock=lambda: AT,
        turn=PublicTurn(
            persons=scenario.persons, registry=ToolRegistry(), runner=writes, metrics=metrics,
            doctrine_store=DoctrineStore(Path("nora/doctrine"), metrics=metrics),
            canary="fixture-canary", limits={}, timeout_seconds=30, clock=lambda: AT))


@pytest.mark.parametrize("target", [
    None, {"item_handle": "not-a-post"},
    {"link": "https://www.instagram.com/p/A/?t=sk-" + "a1" * 24},
], ids=["done", "refused", "private-link"])
async def test_no_message_follows_an_act_of_her_own_done_or_tried(
    world: _World, target: dict[str, str] | None,
) -> None:
    await world.intend()
    (act, message), sent = await world.come_due(_STRAY, target=target)
    assert (act["status"] == "ok", len(world.done())) == (target is None, target is None)
    assert (message["status"], sent) == ("refused", [])
    assert "End now, without a message" in message["note"]
    outputs = (await _rows(world.scenario.engine, NORA_PASS_OUTPUT)).values()
    assert [output["silence_reason"] for output in outputs
            if output["output_kind"] == "silence"] == [ACTED_INSTEAD]


async def test_a_message_written_before_the_like_in_its_step_is_not_sent(
    world: _World,
) -> None:
    await world.intend()
    (message, act), sent = await world.come_due(_STRAY, at_once=True)
    assert (act["status"], message["status"], sent) == ("ok", "refused", [])


async def test_a_reaction_is_no_way_around_the_silence_after_a_like(world: _World) -> None:
    await world.scenario.item("said-before", "Generated words before", at=world.now)
    await world.intend()
    (_, reaction), _ = await world.come_due(
        ("message_send", {"reaction": "👍", "reply_to": 1}))
    assert (reaction["status"], reaction["note"][:16]) == ("refused", "Nothing was sent")


async def test_a_member_who_asked_for_the_like_later_hears_about_it(world: _World) -> None:
    await world.asked_for_later()
    (act, message), sent = await world.come_due(("message_send", {"text": "Liked it."}))
    assert (act["status"], message["status"], sent) == ("ok", "ok", ["Liked it."])


async def test_a_member_who_asked_hears_that_the_like_failed(world: _World) -> None:
    world.bridge.default_outcome = ActionOutcome(ok=False, failure=ActionFailureKind.UNAVAILABLE)
    await world.asked_for_later()
    (act, message), sent = await world.come_due(("message_send", {"text": "It did not work."}))
    assert (act["status"], message["status"], sent) == ("unavailable", "ok", ["It did not work."])


async def test_unsent_words_wait_for_a_pass_that_can_read_whom_they_are_owed(
    world: _World,
) -> None:
    await world.asked_for_later()
    tell: Call = ("message_send", {"text": "Liked it."})
    with ExitStack() as broken:
        (act, message), sent = await world.come_due(tell, before_words=lambda: broken.enter_context(
            refuse_count(world.scenario.engine, "pg_current_snapshot")))
    assert (act["status"], message["status"], sent) == ("ok", "held_for_review", [])
    assert "Nobody asked" not in message["note"]

    (again, message), sent = await world.come_due(tell)
    assert (again["reason"], message["status"], sent) == (
        "proactive_done_before", "ok", ["Liked it."])
    assert len(world.done()) == 1
