"""A member's post, story or account, the reflection that intends a like, a comment or a follow,
and the pass of her own that does it.

The models are scripted, but each takes its handles from the prompt it was really shown."""

import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nora.agent.dreamer import RegistryToolSource
from nora.agent.registry import ToolRegistry
from nora.app.own_comment import OwnComments
from nora.app.public_turn import PublicTurn
from nora.doctrine.loader import DoctrineStore
from nora.domain.social_actions import WriteCap
from nora.domain.social_stream import SocialItem
from nora.domain.ticks import tick_of_at
from nora.infra.social import PersonsSubjectIndex
from nora.infra.social.summons_client import InstagramSummonsClient
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory import ActEnvelope, WakeClaim, WakeClosed
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.recorded_social_items import SqlRecordedSocialItems
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.social.app.actions import SocialActionExecutor
from nora.testing import FakeAgentRunner, FakeRosterSource, FakeSocialActionAdapter
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_pass_leftovers import opening, wiring
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_runner import WakeModel, runner
from tests.unit.summons_bridge import FakeSummonsBridge, serve

_CAPTION = "First pot from the new kiln!"
_CONTENT = "Like the post about the first pot, with no message, because they waited weeks for it."
#: Known to the unit alone: in the intention, in a claim and in the room.
_UNIT_ONLY = "their studio in the harbour flat closes in March"
_WORDS = "That glaze came out of the kiln like rain."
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


class _Acts(ScriptedRunner):
    """Does one act, on the post by the handle its prompt gives or on a person, then ends."""

    def __init__(self, tool: str, **arguments: str) -> None:
        super().__init__()
        self.tool, self.arguments = tool, arguments

    async def invoke(self, **call: Any):
        target = {} if "person" in self.arguments else {
            "item_handle": _handle(call["tag_message"], _CAPTION)}
        self.scripts = iter([((self.tool, {**self.arguments, **target}),)])
        return await super().invoke(**call)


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

    async def intend(self, content: str = _CONTENT) -> str:
        return await self.reflect("intends-an-act", lambda prompt: opening(
            content=content, owed_to=PERSON, delivery="choose_moment", rooms=[f"signal:{ROOM}"],
            trigger={"kind": "time", "at": (self.now + timedelta(minutes=5)).isoformat()},
            citations=[_handle(prompt, _CAPTION)]))

    async def come_due(
        self, tool: str = "social_engage", content: str = _CONTENT, **arguments: str,
    ) -> tuple[Any, list[str]]:
        """The pass that takes the intention up: the tool's answers, and what a room was sent."""
        self.now += timedelta(minutes=6)
        await SqlDueSchedules(self.scenario.engine).publish_due(tick_of_at(self.now))
        speaker = _Acts(tool, **(arguments or {"action": "like"}))
        poller, sender, _ = setup(
            self.scenario, speaker, now=lambda: self.now, social_actions=self.executor,
            roster=FakeRosterSource(groups={ROOM: (frozenset({"account-1"}),)}))
        await poller.poll()
        await poller.poll()
        [answer] = speaker.results
        self.remembered = speaker.calls[0]["tag_message"]
        assert content in speaker.calls[0]["tag_message"].split("<intention_due_now ", 1)[1]
        return answer, sender.texts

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
    assert "1 social action (done); ended silent" in second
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
    first = await world.intend(content)
    assert "never tried to: Fixture reader\n" in first

    answer, sent = await world.come_due(
        "social_relation", content, action="follow", person="Fixture reader")
    assert (answer["status"], sent) == ("ok", [])
    assert world.done() == [(WriteCap.FOLLOW, "account:1001")]
    second = await world.reflect("settles-the-follow", lambda prompt: {
        "op": "drop", "base": _handle(prompt, content)})
    assert "1 social action (done); ended silent" in second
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
        first = await world.intend(content)
        assert "social_publish" in first
        answer, sent = await world.come_due("social_publish", content, action="comment")
    assert (answer["status"], answer["comment"], sent) == ("ok", _WORDS, [])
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
